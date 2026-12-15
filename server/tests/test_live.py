"""The live tier: a short real session on Gemini Live, with no screen and no microphone.

It spends free quota, so it never runs by default or in CI. Run it by hand:

    uv run pytest -m live -s

It needs GEMINI_API_KEY in .env at the repository root.
"""

import asyncio

import pytest
from pipecat.frames.frames import LLMFullResponseEndFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.worker import PipelineWorker
from pipecat.workers.runner import WorkerRunner

from tizzai.config import load_config
from tizzai.gemini import gemini_live
from tizzai.lesson import load_lesson
from tizzai.session import Session
from tizzai.testing import HeadlessDevice
from tizzai.trace import read_trace

pytestmark = pytest.mark.live


class SegmentGiven(BaseObserver):
    """Set once the tutor ends a reply after the last of the segment's shapes was drawn."""

    def __init__(self, device: HeadlessDevice, shapes: int) -> None:
        super().__init__()
        self.event = asyncio.Event()
        self._device = device
        self._shapes = shapes

    async def on_push_frame(self, data: FramePushed) -> None:
        if isinstance(data.frame, LLMFullResponseEndFrame) and data.first_push:
            if len(self._device.board_ops()) >= self._shapes:
                self.event.set()


async def test_a_short_real_session_draws_both_shapes_as_the_tutor_names_them():
    config = load_config()
    lesson = load_lesson(config.lesson_path)
    session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    device = HeadlessDevice()
    ended = SegmentGiven(device, shapes=len(lesson.segments[0].shapes))
    worker = PipelineWorker(
        session.pipeline(gemini_live(config, session), transport_out=device),
        observers=[*session.observers(), ended],
        cancel_on_idle_timeout=False,
    )

    @worker.event_handler("on_pipeline_started")
    async def started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(ended.event.wait(), timeout=60)
        await asyncio.sleep(1)
    finally:
        await runner.cancel()
        await running
        session.end()

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        print(event)

    sentences = [e for e in trace if e["type"] == "tutor_sentence"]
    assert sentences, "the tutor said nothing"
    drawn = {e["op"]["shape"]["id"]: e["t"] for e in trace if e["type"] == "board_op"}
    assert set(drawn) == {s.id for s in lesson.segments[0].shapes}
    assert [op["shape"]["id"] for op in device.board_ops()] == list(drawn)

    late = []
    for shape in lesson.segments[0].shapes:
        naming = next((s for s in sentences if shape.label.lower() in s["text"].lower()), None)
        if naming and drawn[shape.id] > naming["started_at"]:
            late.append((shape.id, drawn[shape.id], naming))
    assert late == [], f"shapes drawn after the sentence that names them: {late}"
