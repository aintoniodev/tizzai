"""The session server's front door: one session, every device connected to it, one voice device.

The server runs one session at a time (one learner). Devices reach it two ways:

- **Board** (every device): a WebSocket at ``/api/board?device=<id>``. On connect a
  device gets a board snapshot and who has the voice, then every board operation and
  every change of voice device, in order. A device that drops reconnects and gets a
  fresh snapshot, so it catches up on what it missed.
- **Voice** (one device at a time): Pipecat's SmallWebRTC offer at
  ``/api/offer?session_id=<device id>``. Each voice connection runs its own pipeline
  and speech-to-speech connection on the shared session. A new voice connection takes
  the voice: the previous one is stopped, which moves the microphone and speaker.

Messages from the server on the board WebSocket, besides board operations and
snapshots (:mod:`tizzai.board`)::

    {"type": "voice-device", "device": "<id>" | null}
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from loguru import logger
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.llm_service import LLMService
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from tizzai.session import Session

VOICE_DEVICE = "voice-device"

transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
}


class DeviceLink:
    """One device's board connection: what the server still has to send it."""

    def __init__(self, device: str) -> None:
        self.device = device
        self.outbox: asyncio.Queue[dict] = asyncio.Queue()

    def send(self, message: dict) -> None:
        self.outbox.put_nowait(message)


class SessionHost:
    """Holds the one session and relays it to every connected device."""

    def __init__(self, new_session: Callable[[], Session]) -> None:
        self._new_session = new_session
        self._session: Session | None = None
        self._links: set[DeviceLink] = set()
        self.voice_device: str | None = None
        self._voice_runner: WorkerRunner | None = None

    @property
    def session(self) -> Session:
        if self._session is None:
            self._session = self._new_session()
            self._session.board.listen(self._broadcast)
            logger.info(f"Session trace: {self._session.trace_path}")
        return self._session

    def connect(self, device: str) -> DeviceLink:
        """A device opens the board: it gets the snapshot, then everything live."""
        link = DeviceLink(device)
        # No await between the snapshot and joining the broadcast: nothing is lost or repeated.
        link.send(self.session.board.snapshot())
        link.send(self._voice_message())
        self._links.add(link)
        return link

    def disconnect(self, link: DeviceLink) -> None:
        self._links.discard(link)

    async def take_voice(self, device: str, runner: WorkerRunner) -> None:
        """``device`` becomes the voice device; the previous voice connection stops."""
        previous, self._voice_runner = self._voice_runner, runner
        self._set_voice_device(device)
        if previous is not None:
            await previous.cancel()

    def release_voice(self, runner: WorkerRunner) -> None:
        """A voice connection ended; if it still had the voice, nobody has it now."""
        if self._voice_runner is runner:
            self._voice_runner = None
            self._set_voice_device(None)

    async def end_session(self) -> None:
        """End the session; the next device or voice connection starts a new one."""
        runner, self._voice_runner = self._voice_runner, None
        if runner is not None:
            await runner.cancel()
        self.voice_device = None
        if self._session is not None:
            self._session.end()
            self._session = None
        if self._links:
            for link in self._links:
                link.send(self.session.board.snapshot())
            self._broadcast(self._voice_message())

    def close(self) -> None:
        """The server stops: the session ends with it."""
        if self._session is not None:
            self._session.end()

    def _set_voice_device(self, device: str | None) -> None:
        if device == self.voice_device:
            return
        self.voice_device = device
        self.session.voice_device_changed(device)
        self._broadcast(self._voice_message())

    def _voice_message(self) -> dict:
        return {"type": VOICE_DEVICE, "device": self.voice_device}

    def _broadcast(self, message: dict) -> None:
        for link in self._links:
            link.send(message)


def add_board_routes(app: FastAPI, host: SessionHost) -> None:
    """The board WebSocket every device opens, under ``/api`` like the WebRTC offer."""

    @app.get("/api/board/health")
    async def health() -> dict:
        return {"ok": True}

    @app.websocket("/api/board")
    async def board(websocket: WebSocket, device: str = "unknown") -> None:
        await websocket.accept()
        link = host.connect(device)

        async def send() -> None:
            while True:
                await websocket.send_text(json.dumps(await link.outbox.get(), ensure_ascii=False))

        sending = asyncio.create_task(send())
        try:
            # Devices send nothing yet; learner annotations (#8) will arrive here.
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            host.disconnect(link)
            sending.cancel()


def voice_bot(
    host: SessionHost, speech_to_speech: Callable[[Session], LLMService]
) -> Callable[[RunnerArguments], Awaitable[None]]:
    """Pipecat's runner calls the returned ``bot`` once per voice connection."""

    async def bot(runner_args: RunnerArguments) -> None:
        # The device posts its offer to /api/offer?session_id=<device id>: the
        # runner passes that query parameter on, and drops the offer's requestData.
        device = runner_args.session_id or "unknown"
        session = host.session
        transport = await create_transport(runner_args, transport_params)
        pipeline = session.pipeline(
            speech_to_speech(session),
            transport_in=transport.input(),
            transport_out=transport.output(),
        )
        worker = PipelineWorker(
            pipeline,
            params=PipelineParams(enable_metrics=True),
            observers=session.observers(),
            idle_timeout_secs=runner_args.pipeline_idle_timeout_secs,
            processor_unusable_policy=ProcessorUnusablePolicy.END,
        )
        runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)

        @worker.rtvi.event_handler("on_client_ready")
        async def on_client_ready(rtvi):
            # The device listens for board operations from here on, so none is lost.
            await session.start(worker)

        @transport.event_handler("on_client_disconnected")
        async def on_client_disconnected(transport, client):
            await runner.cancel()

        await host.take_voice(device, runner)
        await runner.add_workers(worker)
        try:
            await runner.run()
        finally:
            host.release_voice(runner)

    return bot


def serve(host: SessionHost, bot: Callable[[RunnerArguments], Awaitable[None]]) -> None:
    """Run Pipecat's runner (WebRTC) with the board routes, until the server stops."""
    from pipecat.runner.run import app
    from pipecat.runner.run import main as run

    add_board_routes(app, host)
    if "-t" not in sys.argv and "--transport" not in sys.argv:
        sys.argv += ["--transport", "webrtc"]
    sys.modules["__main__"].bot = bot  # Pipecat's runner looks for bot() in __main__
    try:
        run()
    finally:
        host.close()
