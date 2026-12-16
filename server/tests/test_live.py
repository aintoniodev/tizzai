"""The live tier: a short real session on Gemini Live, with no screen and no microphone.

It spends free quota, so it never runs by default or in CI. Run it by hand:

    uv run pytest -m live -s

It needs GEMINI_API_KEY in .env at the repository root.
"""

import asyncio

import pytest
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
from pipecat.workers.runner import WorkerRunner
from tizzai.config import load_config
from tizzai.gemini import gemini_live
from tizzai.lesson import load_lesson
from tizzai.lessons import LessonCatalog
from tizzai.session import Session
from tizzai.testing import HeadlessDevice
from tizzai.trace import read_trace

pytestmark = pytest.mark.live


def after_the_opening(trace) -> list[dict]:
    """The tutor's sentences after the first one, which gives the narrative thread."""
    return [e for e in trace if e["type"] == "tutor_sentence"][1:]


def segment_given(trace, shapes) -> bool:
    """Every shape is drawn and named by a sentence the tutor said after its opening."""
    drawn = {e["op"]["shape"]["id"] for e in trace if _adds_shape(e)}
    said = " ".join(e["text"].lower() for e in after_the_opening(trace))
    return all(s.id in drawn and s.label.lower() in said for s in shapes)


def _adds_shape(event) -> bool:
    return event["type"] == "board_op" and event["op"]["op"] == "add-shape"


async def test_a_short_real_session_opens_with_the_thread_and_draws_each_shape_as_it_names_it():
    config = load_config()
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    lesson = load_lesson(catalog.path(config.default_lesson))
    session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    device = HeadlessDevice()
    worker = PipelineWorker(
        session.pipeline(gemini_live(config, session), transport_out=device),
        observers=session.observers(),
        cancel_on_idle_timeout=False,
    )

    @worker.event_handler("on_pipeline_started")
    async def started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    shapes = lesson.segments[0].shapes
    try:
        for _ in range(120):  # up to a minute
            await asyncio.sleep(0.5)
            if segment_given(read_trace(session.trace_path), shapes):
                break
        await asyncio.sleep(1)
    finally:
        await runner.cancel()
        await running
        session.end()

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        print(event)

    opening = next(e for e in trace if e["type"] == "tutor_sentence")
    assert opening["text"].rstrip(".") == lesson.thread.rstrip("."), (
        "it did not open with the thread"
    )
    sentences = after_the_opening(trace)
    assert segment_given(trace, shapes), "the tutor did not draw and name every shape"
    drawn = {e["op"]["shape"]["id"]: e["t"] for e in trace if _adds_shape(e)}
    added = [op["shape"]["id"] for op in device.board_ops() if op["op"] == "add-shape"]
    assert added == list(drawn)

    late = []
    for shape in shapes:
        naming = next((s for s in sentences if shape.label.lower() in s["text"].lower()), None)
        if naming and drawn[shape.id] > naming["started_at"]:
            late.append((shape.id, drawn[shape.id], naming))
    assert late == [], f"shapes drawn after the sentence that names them: {late}"


async def test_a_real_session_resumes_after_its_connection_drops_mid_segment():
    """Drops the real socket while the tutor speaks; the session must carry on."""
    config = load_config()
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    lesson = load_lesson(catalog.path(config.default_lesson))
    session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    service = gemini_live(config, session)
    worker = PipelineWorker(
        session.pipeline(service, transport_out=HeadlessDevice()),
        observers=session.observers(),
        cancel_on_idle_timeout=False,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    @worker.event_handler("on_pipeline_started")
    async def started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    dropped = False
    try:
        for _ in range(120):  # up to a minute
            await asyncio.sleep(0.5)
            trace = read_trace(session.trace_path)
            drawn = any(e["type"] == "board_op" for e in trace)
            # Private Pipecat state; pipecat-ai is pinned.
            if not dropped and drawn and service._session_resumption_handle:
                await service._session._ws.close(code=1011)
                dropped = True
            if dropped and _named_after_reconnection(trace, "juez"):
                break
        await asyncio.sleep(1)
    finally:
        await runner.cancel()
        await running
        session.end()

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        print({**event, "resumption_handle": "..."} if "resumption_handle" in event else event)

    [reconnection] = [e for e in trace if e["type"] == "reconnection"]
    assert reconnection["reason"] == "connection_lost"
    assert reconnection["resumption_handle"]
    assert _named_after_reconnection(trace, "juez"), "the tutor did not carry on the segment"


def _named_after_reconnection(trace, word) -> bool:
    reconnections = [e["t"] for e in trace if e["type"] == "reconnection"]
    return bool(reconnections) and any(
        e["type"] == "tutor_sentence"
        and e["started_at"] > reconnections[0]
        and word in e["text"].lower()
        for e in trace
    )


def circle_around(shape) -> dict:
    """A pencil loop around a tutor shape, as Excalidraw sends it."""
    import math

    from tizzai.annotation import SHAPE_SIZES

    w, h = SHAPE_SIZES[shape.kind]
    cx, cy, rx, ry = shape.x + w / 2, shape.y + h / 2, w * 0.65, h * 0.75
    points = [
        (rx * math.cos(2 * math.pi * 0.95 * i / 40), ry * math.sin(2 * math.pi * 0.95 * i / 40))
        for i in range(41)
    ]
    x0, y0 = cx + points[0][0], cy + points[0][1]
    return {
        "id": "lapiz-live",
        "type": "freedraw",
        "x": x0,
        "y": y0,
        "width": 2 * rx,
        "height": 2 * ry,
        "points": [[cx + px - x0, cy + py - y0] for px, py in points],
    }


async def test_after_the_learner_circles_a_shape_the_tutor_mentions_it():
    config = load_config()
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    lesson = load_lesson(catalog.path(config.default_lesson))
    session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    worker = PipelineWorker(
        session.pipeline(gemini_live(config, session), transport_out=HeadlessDevice()),
        observers=session.observers(),
        cancel_on_idle_timeout=False,
    )

    @worker.event_handler("on_pipeline_started")
    async def started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    shapes = lesson.segments[0].shapes
    circled = shapes[-1]
    mentioned = False
    try:
        for _ in range(120):  # the segment is given: up to a minute
            await asyncio.sleep(0.5)
            if segment_given(read_trace(session.trace_path), shapes):
                break
        await asyncio.sleep(4)  # the tutor asks its check question and waits
        await session.annotate(circle_around(circled), device="live")
        circled_at = session.trace.now()
        for _ in range(60):  # up to 30 s for the tutor to answer
            await asyncio.sleep(0.5)
            said = [
                e["text"].lower()
                for e in read_trace(session.trace_path)
                if e["type"] == "tutor_sentence" and e["started_at"] >= circled_at
            ]
            if any(circled.label.lower() in s for s in said):
                mentioned = True
                await asyncio.sleep(2)
                break
    finally:
        await runner.cancel()
        await running
        session.end()

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        if event["type"] in ("tutor_sentence", "annotation", "learner_said"):
            print(event)
    [annotation] = [e for e in trace if e["type"] == "annotation"]
    assert annotation["encircles"] == [circled.id]
    assert mentioned, f"the tutor never mentioned {circled.label!r} after it was circled"
