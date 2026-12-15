"""The live session server: Gemini Live over SmallWebRTC, with the laptop as the voice device.

Run it with ``uv run tizzai`` (see the README). It serves Pipecat's runner on
http://localhost:7860: the board client posts its WebRTC offer to ``/api/offer``.
"""

import sys

from loguru import logger
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from tizzai.config import load_config
from tizzai.gemini import gemini_live
from tizzai.lesson import load_lesson
from tizzai.session import Session

transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
}


async def bot(runner_args: RunnerArguments) -> None:
    """Pipecat's runner calls this once per device that connects."""
    config = load_config()
    transport = await create_transport(runner_args, transport_params)
    session = Session(
        load_lesson(config.lesson_path), trace_dir=config.trace_dir, model=config.model
    )
    logger.info(f"Session trace: {session.trace_path}")

    pipeline = session.pipeline(
        gemini_live(config, session),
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

    @worker.rtvi.event_handler("on_client_ready")
    async def on_client_ready(rtvi):
        # The device listens for board operations from here on, so none is lost.
        await session.start(worker)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        await runner.cancel()

    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)
    try:
        await runner.run()
    finally:
        session.end()


def main() -> None:
    from pipecat.runner.run import main as run

    if "-t" not in sys.argv and "--transport" not in sys.argv:
        sys.argv += ["--transport", "webrtc"]
    sys.modules["__main__"].bot = bot  # Pipecat's runner looks for bot() in __main__
    run()


if __name__ == "__main__":
    main()
