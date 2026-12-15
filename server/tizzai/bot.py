"""The live session server: Gemini Live over SmallWebRTC, with the laptop as the voice device.

Run it with ``uv run tizzai`` (see the README). It serves Pipecat's runner on
http://localhost:7860. The board client lists the lessons at ``/api/lessons`` and
posts its WebRTC offer to ``/api/offer``, naming the chosen lesson in the offer's
request data (``{"lesson": "<id>"}``).
"""

import sys
from pathlib import Path

from fastapi import APIRouter
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from tizzai.config import load_config
from tizzai.gemini import gemini_live
from tizzai.lesson import LessonError
from tizzai.lessons import LessonCatalog
from tizzai.session import Session, SessionRefused

transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
}


async def bot(runner_args: RunnerArguments) -> None:
    """Pipecat's runner calls this once per device that connects."""
    config = load_config()
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    try:
        lesson = chosen_lesson(catalog, runner_args.body, default=config.default_lesson)
        session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    except (LessonError, SessionRefused) as error:
        logger.error(f"Session refused: {error}")
        if connection := getattr(runner_args, "webrtc_connection", None):
            await connection.disconnect()
        return
    logger.info(f"Session trace: {session.trace_path}")
    transport = await create_transport(runner_args, transport_params)

    pipeline = session.pipeline(
        gemini_live(config, session),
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


def chosen_lesson(catalog: LessonCatalog, body, *, default: str) -> Path:
    """The file of the lesson the device chose in its offer, or of the default lesson."""
    choice = body.get("lesson") if isinstance(body, dict) else None
    return catalog.path(choice or default)


def lesson_routes(catalog: LessonCatalog) -> APIRouter:
    router = APIRouter()

    @router.get("/api/lessons")
    def lessons() -> list[dict]:
        """Every lesson for the picker; a lesson with problems is listed but cannot start."""
        return [entry.to_json() for entry in catalog.entries()]

    return router


def main() -> None:
    from pipecat.runner.run import app
    from pipecat.runner.run import main as run

    config = load_config()
    app.include_router(lesson_routes(LessonCatalog(config.public_lessons, config.private_lessons)))
    if "-t" not in sys.argv and "--transport" not in sys.argv:
        sys.argv += ["--transport", "webrtc"]
    sys.modules["__main__"].bot = bot  # Pipecat's runner looks for bot() in __main__
    run()


if __name__ == "__main__":
    main()
