"""The session server's front door: one session, every device connected to it, one voice device.

The server runs one session at a time (one learner). Devices reach it two ways:

- **Board** (every device): a WebSocket at ``/api/board?device=<id>``. On connect a
  device gets a board snapshot and who has the voice, then every board operation and
  every change of voice device, in order. A device that drops reconnects and gets a
  fresh snapshot, so it catches up on what it missed.
- **Lesson**: the device that starts a lesson posts ``{"lesson": "<id>"}`` to
  ``/api/session``. Choosing the lesson the session already gives keeps the session
  (the voice moves, the lesson goes on). Choosing another while a session runs is
  refused with ``409 {"running": "<id>"}``: the device asks the learner, and posts
  again with ``"confirm": true`` once they confirm. That ends the session (its voice
  connection is hung up, its trace closes) and starts a new one, and every device gets
  the new, empty board. A lesson that does not exist or is broken is refused with
  ``422 {"problems": [...]}`` and the session goes on.
  Pipecat's offer route drops the offer's request data, so the choice cannot travel
  with the offer.
- **Voice** (one device at a time): Pipecat's SmallWebRTC offer at
  ``/api/offer?session_id=<device id>``. Each voice connection runs its own pipeline
  and speech-to-speech connection on the shared session. A new voice connection takes
  the voice: the previous one is stopped, which moves the microphone and speaker.

Messages from the server on the board WebSocket, besides board operations and
snapshots (:mod:`tizzai.board`)::

    {"type": "voice-device", "device": "<id>" | null}
    {"type": "lesson", "lesson": "<id>" | null}   # the lesson the session gives, if any

Messages from a device: the pause and resume buttons, and the learner's marks
(annotations). Each mark becomes a board operation, so every device gets it, a
late one in its snapshot, and the tutor is told what it marks
(:meth:`tizzai.session.Session.annotate`)::

    {"type": "pause"}
    {"type": "resume"}
    {"type": "annotate", "element": <Excalidraw element>}   # a new or changed mark
    {"type": "erase", "id": "<mark id>"}

A mark the board cannot take is dropped, and so is a button or a mark sent while
no lesson is on: it opens none.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Body, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.llm_service import LLMService
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from tizzai.board import BOARD_SNAPSHOT, BoardError
from tizzai.lesson import LessonError
from tizzai.session import BUTTONS, Session, SessionRefused

VOICE_DEVICE = "voice-device"
EMPTY_BOARD = {"type": BOARD_SNAPSHOT, "session": None, "seq": 0, "ops": []}

transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
}


class SessionRunning(Exception):
    """Another lesson was chosen while a session runs, without the learner's confirmation."""

    def __init__(self, running: str) -> None:
        super().__init__(f"a session of '{running}' is running")
        self.running = running


class DeviceLink:
    """One device's board connection: what the server still has to send it."""

    def __init__(self, device: str) -> None:
        self.device = device
        self.outbox: asyncio.Queue[dict] = asyncio.Queue()

    def send(self, message: dict) -> None:
        self.outbox.put_nowait(message)


class SessionHost:
    """Holds the one session and relays it to every connected device.

    ``new_session(lesson)`` opens a session of a lesson, by id; ``None`` means the
    default lesson. The session, with its lesson and where the lesson is, outlives
    every voice connection.
    """

    def __init__(self, new_session: Callable[[str | None], Session]) -> None:
        self._new_session = new_session
        self._session: Session | None = None
        self._links: set[DeviceLink] = set()
        self.voice_device: str | None = None
        self._voice_runner: WorkerRunner | None = None
        # One lesson start at a time: ending a session awaits its voice hanging up.
        self._starting = asyncio.Lock()

    @property
    def session(self) -> Session:
        """The session; a voice connection with no lesson chosen opens the default one."""
        if self._session is None:
            self._open(self._new_session(None))
        assert self._session is not None
        return self._session

    async def start_lesson(self, lesson: str, *, confirm: bool = False) -> Session:
        """A device starts a lesson; raises LessonError or SessionRefused if it cannot be given.

        Another lesson replaces a running session only once the learner confirmed it:
        without ``confirm``, raises SessionRunning and nothing changes.
        """
        async with self._starting:
            if self._session is not None and self._session.lesson.id == lesson:
                return self._session
            if self._session is not None and not confirm:
                raise SessionRunning(self._session.lesson.id)
            session = self._new_session(lesson)  # refused before the current session ends
            await self.end_session()
            self._open(session)
            return session

    def _open(self, session: Session) -> None:
        self._session = session
        # A pipeline still winding down on an ended session must not reach the devices.
        session.board.listen(lambda message: self._session is session and self._broadcast(message))
        logger.info(f"Session trace: {session.trace_path}")
        self._broadcast(session.board.snapshot())
        self._broadcast(self._lesson_message())

    def connect(self, device: str) -> DeviceLink:
        """A device opens the board: it gets the snapshot, then everything live."""
        link = DeviceLink(device)
        # No await between the snapshot and joining the broadcast: nothing is lost or repeated.
        link.send(self._session.board.snapshot() if self._session else EMPTY_BOARD)
        link.send(self._voice_message())
        link.send(self._lesson_message())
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

    def has_voice(self, runner: WorkerRunner) -> bool:
        """Whether ``runner`` is the voice connection of the running session."""
        return self._voice_runner is runner

    def release_voice(self, runner: WorkerRunner) -> None:
        """A voice connection ended; if it still had the voice, nobody has it now."""
        if self._voice_runner is runner:
            self._voice_runner = None
            self._set_voice_device(None)

    async def receive(self, device: str, message: object) -> None:
        """A message from a device's board link: a button pressed, or a learner's mark."""
        session = self._session
        if session is None or not isinstance(message, dict):
            return
        try:
            if message.get("type") in BUTTONS:
                await session.press(message["type"])
            elif message.get("type") == "annotate":
                await session.annotate(message.get("element"), device=device)  # type: ignore[arg-type]
            elif message.get("type") == "erase":
                await session.erase(str(message.get("id")), device=device)
        except BoardError as error:
            logger.warning(f"Dropped a mark from {device}: {error}")

    async def end_session(self) -> None:
        """End the session; the next device or voice connection starts a new one."""
        runner, self._voice_runner = self._voice_runner, None
        if runner is not None:
            await runner.cancel()
        self.voice_device = None
        if self._session is not None:
            self._session.end()
            self._session = None
        self._broadcast(EMPTY_BOARD)
        self._broadcast(self._voice_message())
        self._broadcast(self._lesson_message())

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

    def _lesson_message(self) -> dict:
        return {"type": "lesson", "lesson": self._session.lesson.id if self._session else None}

    def _broadcast(self, message: dict) -> None:
        for link in self._links:
            link.send(message)


def add_board_routes(app: FastAPI, host: SessionHost) -> None:
    """The board WebSocket every device opens and the lesson choice, under ``/api``."""

    @app.post("/api/session")
    async def start_lesson(
        lesson: str = Body(embed=True), confirm: bool = Body(False, embed=True)
    ) -> JSONResponse:
        try:
            session = await host.start_lesson(lesson, confirm=confirm)
        except SessionRunning as running:
            return JSONResponse({"running": running.running}, status_code=409)
        except (LessonError, SessionRefused) as error:
            return JSONResponse({"problems": error.problems}, status_code=422)
        return JSONResponse({"lesson": session.lesson.id})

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
            while True:
                await host.receive(device, _parse(await websocket.receive_text()))
        except WebSocketDisconnect:
            pass
        finally:
            host.disconnect(link)
            sending.cancel()


def _parse(text: str) -> dict:
    try:
        message = json.loads(text)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def voice_bot(
    host: SessionHost, speech_to_speech: Callable[[Session], LLMService]
) -> Callable[[RunnerArguments], Awaitable[None]]:
    """Pipecat's runner calls the returned ``bot`` once per voice connection."""

    async def bot(runner_args: RunnerArguments) -> None:
        # The device posts its offer to /api/offer?session_id=<device id>: the
        # runner passes that query parameter on, and drops the offer's requestData.
        device = runner_args.session_id or "unknown"
        transport = await create_transport(runner_args, transport_params)
        # The session is taken after the last await before take_voice: a lesson
        # switch while the connection was set up gives it the new session.
        try:
            session = host.session
        except (LessonError, SessionRefused) as error:
            # No lesson was chosen and the default one cannot be given.
            logger.error(f"Session refused: {error}")
            await _hang_up(runner_args)
            return
        pipeline = session.pipeline(
            speech_to_speech(session),
            transport_in=transport.input(),
            transport_out=transport.output(),
            # Marks when the learner starts and stops speaking, for the trace only.
            vad=SileroVADAnalyzer(),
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
        if not host.has_voice(runner):
            # The session ended, or another device took the voice, while this one took it.
            await _hang_up(runner_args)
            return
        await runner.add_workers(worker)
        try:
            await runner.run()
        finally:
            session.voice_ended(worker)
            host.release_voice(runner)

    return bot


async def _hang_up(runner_args: RunnerArguments) -> None:
    if connection := getattr(runner_args, "webrtc_connection", None):
        await connection.disconnect()


def serve(
    host: SessionHost, bot: Callable[[RunnerArguments], Awaitable[None]], *routers: APIRouter
) -> None:
    """Run Pipecat's runner (WebRTC) with the board routes, until the server stops."""
    from pipecat.runner.run import app
    from pipecat.runner.run import main as run

    add_board_routes(app, host)
    for router in routers:
        app.include_router(router)
    if "-t" not in sys.argv and "--transport" not in sys.argv:
        sys.argv += ["--transport", "webrtc"]
    sys.modules["__main__"].bot = bot  # Pipecat's runner looks for bot() in __main__
    try:
        run()
    finally:
        host.close()
