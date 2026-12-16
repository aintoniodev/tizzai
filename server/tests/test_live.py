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


async def learner_voice(config, text: str) -> bytes:
    """``text`` spoken out loud, as 16 kHz mono PCM: Gemini Live reads it, as a learner would."""
    import numpy as np
    from google import genai
    from pipecat.services.google.utils import gemini_api_http_options

    client = genai.Client(api_key=config.api_key, http_options=gemini_api_http_options(None))
    setup = {
        "response_modalities": ["AUDIO"],
        "system_instruction": "You read sentences aloud in Spanish, word for word.",
    }
    audio = bytearray()
    async with client.aio.live.connect(model=config.model, config=setup) as voice:
        await voice.send_realtime_input(
            text=f"Lee en voz alta esta frase, tal cual, sin decir nada más: «{text}»"
        )
        async for message in voice.receive():
            content = message.server_content
            if content and content.model_turn:
                for part in content.model_turn.parts or []:
                    if part.inline_data and part.inline_data.data:
                        audio += part.inline_data.data
            if content and content.turn_complete:
                break
    samples = np.frombuffer(bytes(audio), dtype=np.int16).astype(np.float32)
    at_16k = np.interp(np.arange(0, len(samples), 1.5), np.arange(len(samples)), samples)
    return at_16k.astype(np.int16).tobytes()


async def test_a_real_interruption_is_timed_in_the_trace():
    """The learner asks a question while the tutor speaks; the trace times the stop and the answer.

    The learner's voice is real speech (Gemini Live reading the question), fed as the
    microphone between stretches of silence, with Silero marking when it starts and stops.
    """
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.frames.frames import InputAudioRawFrame
    from tizzai.checks import interruptions

    config = load_config()
    question = await learner_voice(config, "Perdona, una pregunta: ¿quién lee la respuesta?")
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    lesson = load_lesson(catalog.path(config.default_lesson))
    session = Session(lesson, trace_dir=config.trace_dir, model=config.model)
    worker = PipelineWorker(
        session.pipeline(
            gemini_live(config, session), transport_out=HeadlessDevice(), vad=SileroVADAnalyzer()
        ),
        observers=session.observers(),
        cancel_on_idle_timeout=False,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )
    chunk = 320 * 2  # 20 ms at 16 kHz
    speech: list[bytes] = []
    fed: list[float] = []

    async def microphone() -> None:
        while True:
            if speech and not fed:
                # The exact time the question's audio starts: Silero's onset is an estimate.
                fed.append(session.trace.record("test_question_audio_started")["t"])
            audio = speech.pop(0) if speech else bytes(chunk)
            await worker.queue_frame(InputAudioRawFrame(audio, sample_rate=16000, num_channels=1))
            await asyncio.sleep(0.02)

    @worker.event_handler("on_pipeline_started")
    async def started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    mic = asyncio.create_task(microphone())
    asked = False
    try:
        for _ in range(180):  # up to 90 s
            await asyncio.sleep(0.5)
            trace = read_trace(session.trace_path)
            sentences = [e for e in trace if e["type"] == "tutor_sentence"]
            speaking = sum(e["type"] == "tutor_started_speaking" for e in trace) > sum(
                e["type"] == "tutor_stopped_speaking" for e in trace
            )
            if not asked and len(sentences) >= 1 and speaking:
                # Into the segment, while the tutor speaks.
                speech.extend(question[i : i + chunk] for i in range(0, len(question), chunk))
                asked = True
            found = interruptions(trace)
            if found and found[0].answer_started is not None:
                await asyncio.sleep(8)  # the answer, and the way back to the segment
                break
    finally:
        mic.cancel()
        await runner.cancel()
        await running
        session.end()

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        print(event)
    found = interruptions(trace)
    print(f"\ninterruptions: {found}")
    assert asked, "the tutor never spoke"
    assert found, "the learner's question did not interrupt the tutor"
    first = found[0]
    print(f"stop latency: {first.stop_latency}, answer latency: {first.answer_latency}")
    if first.voice_stopped is not None:
        print(f"stop latency from the question's first audio: {first.voice_stopped - fed[0]}")
    print(f"segment: {first.segment}, resumed: {first.resumed_segment}")
    assert first.voice_stopped is not None
    assert first.answer_started is not None


_voices: dict[str, bytes] = {}


async def spoken(config, text: str) -> bytes:
    """``text`` as the learner's voice, read once per test run."""
    if text not in _voices:
        _voices[text] = await learner_voice(config, text)
    return _voices[text]


SPEAKING = ("tutor_started_speaking", "tutor_stopped_speaking")


class LiveSession:
    """A real session on Gemini Live with a microphone the test speaks into.

    The microphone sends silence until the test gives it speech. Silero marks when
    the learner starts and stops, as it does live.
    """

    CHUNK = 320 * 2  # 20 ms at 16 kHz

    def __init__(self) -> None:
        from pipecat.audio.vad.silero import SileroVADAnalyzer

        self.config = load_config()
        catalog = LessonCatalog(self.config.public_lessons, self.config.private_lessons)
        self.lesson = load_lesson(catalog.path(self.config.default_lesson))
        self.session = Session(
            self.lesson, trace_dir=self.config.trace_dir, model=self.config.model
        )
        self.worker = PipelineWorker(
            self.session.pipeline(
                gemini_live(self.config, self.session),
                transport_out=HeadlessDevice(),
                vad=SileroVADAnalyzer(),
            ),
            observers=self.session.observers(),
            cancel_on_idle_timeout=False,
            processor_unusable_policy=ProcessorUnusablePolicy.END,
        )
        self._speech: list[bytes] = []

    def trace(self) -> list[dict]:
        return read_trace(self.session.trace_path)

    def now(self) -> float:
        return self.session.trace.now()

    def say(self, audio: bytes, label: str) -> float:
        """Speak into the microphone; returns when, on the trace's clock, the speech starts."""
        self._speech.extend(audio[i : i + self.CHUNK] for i in range(0, len(audio), self.CHUNK))
        return self.session.trace.record("test_learner_speaks", text=label)["t"]

    async def _microphone(self) -> None:
        from pipecat.frames.frames import InputAudioRawFrame

        while True:
            audio = self._speech.pop(0) if self._speech else bytes(self.CHUNK)
            await self.worker.queue_frame(
                InputAudioRawFrame(audio, sample_rate=16000, num_channels=1)
            )
            await asyncio.sleep(0.02)

    def tutor_speaking(self, trace) -> bool:
        return sum(e["type"] == "tutor_started_speaking" for e in trace) > sum(
            e["type"] == "tutor_stopped_speaking" for e in trace
        )

    async def until(self, done, seconds: float) -> bool:
        """Wait until ``done(trace)``, for up to ``seconds``."""
        for _ in range(int(seconds / 0.5)):
            await asyncio.sleep(0.5)
            if done(self.trace()):
                return True
        return False

    async def until_quiet(self, after: float, seconds: float = 40, quiet: float = 2.5) -> bool:
        """Wait until the tutor has spoken after ``after`` and been quiet for ``quiet`` s."""

        def done(trace) -> bool:
            spoke = [e["t"] for e in trace if e["type"] == "tutor_stopped_speaking"]
            started = any(e["type"] == "tutor_started_speaking" and e["t"] > after for e in trace)
            return (
                started
                and not self._speech
                and not self.tutor_speaking(trace)
                and self.now() - max(spoke, default=0) > quiet
            )

        return await self.until(done, seconds)

    async def __aenter__(self) -> "LiveSession":
        @self.worker.event_handler("on_pipeline_started")
        async def started(worker, frame):
            await self.session.start(worker)

        self._runner = WorkerRunner(handle_sigint=False)
        await self._runner.add_workers(self.worker)
        self._running = asyncio.create_task(self._runner.run())
        self._mic = asyncio.create_task(self._microphone())
        return self

    async def __aexit__(self, *exc) -> None:
        self._mic.cancel()
        await self._runner.cancel()
        await self._running
        self.session.end()
        print(f"\ntrace: {self.session.trace_path}")
        for event in self.trace():
            if event["type"] not in (
                "board_op",
                "tutor_started_speaking",
                "tutor_stopped_speaking",
            ):
                print(event)


async def test_two_wrong_answers_get_the_hint_then_the_other_way_from_the_server():
    """The learner misses the check question twice; each miss goes through the tool.

    The second wrong answer comes as a question, the way the earlier live runs where
    the tutor corrected it by itself had it.
    """
    config = load_config()
    first = await spoken(config, "No tengo ni idea.")
    second = await spoken(config, "¿El juez escribe otra respuesta mejor?")
    async with LiveSession() as live:
        asked = await live.until(lambda t: any(e["type"] == "check_question" for e in t), 60)
        assert asked, "the tutor never asked its check question"
        await live.until_quiet(after=0)
        await live.until_quiet(after=live.say(first, "No tengo ni idea."))
        await live.until_quiet(after=live.say(second, "¿El juez escribe otra respuesta mejor?"))

    trace = live.trace()
    misses = [e["misses"] for e in trace if e["type"] == "answer_missed"]
    said = [e["text"] for e in trace if e["type"] == "learner_said"]
    print(f"\nlearner said: {said}\nmisses: {misses}")
    assert misses[:2] == [1, 2], "a wrong answer did not go through answer_missed"
    assert any(e["type"] == "another_way" for e in trace)


def _plain(text: str) -> str:
    """Letters and digits only, without case or accents."""
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if c.isalnum() and not unicodedata.combining(c))


async def test_a_question_outside_the_lesson_gets_a_short_answer_then_the_lesson_goes_on():
    """The owner's rule: a short answer, at most two sentences, then back to the thread.

    The question has a clear answer, so the tutor must not say «no lo sé».
    """
    from tizzai.checks import interruptions

    config = load_config()
    question = await spoken(config, "Perdona, ¿cuál es la capital de Francia?")
    async with LiveSession() as live:
        # Back in the lesson: a sentence that names one of its shapes.
        lesson_lines = [_plain(shape.label) for s in live.lesson.segments for shape in s.shapes]

        def back_to_the_lesson(trace) -> bool:
            found = interruptions(trace)
            return bool(found) and any(
                e["type"] == "tutor_sentence"
                and e["started_at"] > found[0].at
                and any(line in _plain(e["text"]) for line in lesson_lines)
                for e in trace
            )

        def into_the_segment(trace) -> bool:
            in_segment = any(e["type"] == "segment_started" for e in trace)
            said = any(e["type"] == "tutor_sentence" for e in trace)
            return in_segment and said and live.tutor_speaking(trace)

        assert await live.until(into_the_segment, 60), "the tutor never got into the segment"
        live.say(question, "Perdona, ¿cuál es la capital de Francia?")
        await live.until(back_to_the_lesson, 45)
        await asyncio.sleep(2)

    trace = live.trace()
    found = interruptions(trace)
    assert found, "the question did not interrupt the tutor"
    first = found[0]
    after = [e for e in trace if e["type"] == "tutor_sentence" and e["started_at"] > first.at]
    lesson_at = next(
        (i for i, e in enumerate(after) if any(line in _plain(e["text"]) for line in lesson_lines)),
        None,
    )
    answer = [e["text"] for e in after[:lesson_at]]
    print(f"\nanswer: {answer}\nthen: {[e['text'] for e in after[lesson_at:]]}")
    print(f"answer latency: {first.answer_latency}")
    assert lesson_at is not None, "the tutor did not go back to the lesson"
    assert 1 <= len(answer) <= 2, f"the answer was not short: {answer}"
    assert "paris" in _plain(" ".join(answer))
    assert "nolose" not in _plain(" ".join(answer))
    assert first.resumed_segment == first.segment


async def test_a_real_session_over_the_websocket_voice_hears_a_question_and_draws(tmp_path):
    """The voice over /api/voice (ADR-0007), from a client on a real socket.

    The server runs the live routes on uvicorn with the real voice bot. A paired
    client opens the WebSocket voice, speaks Pipecat's protobuf frames as the
    board does, sends silence as its microphone, then the learner's question once
    the tutor has started. It must hear the tutor, get a draw operation, and the
    question must reach the tutor: it cuts the tutor off, Gemini transcribes it,
    and the tutor answers.
    """
    import json
    import socket

    import httpx
    import uvicorn
    import websockets
    from fastapi import FastAPI
    from pipecat.frames.frames import (
        InputAudioRawFrame,
        InputTransportMessageFrame,
        OutputAudioRawFrame,
        OutputTransportMessageUrgentFrame,
    )
    from pipecat.serializers.protobuf import ProtobufFrameSerializer
    from test_live_gateway import new_device_key
    from tizzai.host import SessionHost, voice_bot
    from tizzai.live.gateway import add_live_routes
    from tizzai.live.identity import IdentityStore

    config = load_config()
    question = await spoken(config, "Perdona, ¿me lo puedes repetir más despacio?")
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or config.default_lesson),
            trace_dir=config.trace_dir,
            model=config.model,
        )
    )
    app = FastAPI()
    add_live_routes(
        app,
        host,
        IdentityStore(tmp_path / "state"),
        open_pairing=True,
        voice=voice_bot(host, lambda session: gemini_live(config, session)),
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)

    base = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient(base_url=base) as http:
        pairing = (await http.post("/api/pair/code", json={})).json()
        _, jwk = new_device_key()
        claim = await http.post(
            "/api/pair/claim",
            json={"token": pairing["token"], "name": "Python", "public_key_jwk": jwk},
        )
        assert claim.status_code == 200, claim.text
        cookie = f"tizzai_device={http.cookies['tizzai_device']}"

    serializer = ProtobufFrameSerializer()
    chunk = 320 * 2  # 20 ms at 16 kHz
    speech: list[bytes] = []
    heard = {"before": 0, "answer": 0}
    ops: list[dict] = []
    asked = asyncio.Event()

    async def microphone(ws) -> None:
        while True:
            audio = speech.pop(0) if speech else bytes(chunk)
            frame = OutputAudioRawFrame(audio, sample_rate=16000, num_channels=1)
            await ws.send(await serializer.serialize(frame))
            await asyncio.sleep(0.02)

    async def speaker(ws) -> None:
        async for data in ws:
            frame = await serializer.deserialize(data)
            if isinstance(frame, InputAudioRawFrame):
                assert frame.sample_rate == 24000
                cut = any(op["op"] == "freeze" for op in ops)
                heard["answer" if cut else "before"] += len(frame.audio)
            elif isinstance(frame, InputTransportMessageFrame):
                data = frame.message.get("data") or {}
                if frame.message.get("type") == "server-message" and data.get("type") == "board-op":
                    ops.append(data)

    ready = {
        "label": "rtvi-ai",
        "type": "client-ready",
        "id": "ready-1",
        "data": {"version": "1.2.0", "about": {"library": "test_live"}},
    }
    try:
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/api/voice", additional_headers={"Cookie": cookie}
        ) as ws:
            await ws.send(
                await serializer.serialize(OutputTransportMessageUrgentFrame(message=ready))
            )
            tasks = [asyncio.create_task(microphone(ws)), asyncio.create_task(speaker(ws))]
            try:
                for _ in range(180):  # up to 90 s
                    await asyncio.sleep(0.5)
                    if not asked.is_set() and heard["before"] and ops:
                        speech.extend(
                            question[i : i + chunk] for i in range(0, len(question), chunk)
                        )
                        asked.set()
                    session = host.current_session
                    understood = session is not None and any(
                        e["type"] == "learner_said" for e in read_trace(session.trace_path)
                    )
                    if understood and heard["answer"] > 24000 * 2 * 3:  # 3 s of the answer
                        break
            finally:
                for task in tasks:
                    task.cancel()
    finally:
        session = host.current_session
        await host.end_session()
        server.should_exit = True
        await serving

    trace = read_trace(session.trace_path)
    print(f"\ntrace: {session.trace_path}")
    for event in trace:
        if event["type"] in ("tutor_sentence", "learner_said", "voice_lease"):
            print(json.dumps(event, ensure_ascii=False))
    print(f"heard: {heard}, ops: {[op['op'] for op in ops]}")
    assert heard["before"] > 0, "no tutor audio over the WebSocket"
    assert any(op["op"] == "add-shape" for op in ops), "no draw operation over the WebSocket"
    assert asked.is_set(), "the tutor never started"
    assert any(op["op"] == "freeze" for op in ops), "the learner's question never cut in"
    assert heard["answer"] > 0, "the tutor did not answer the learner's question"
    # The question came through at 16 kHz intact: Gemini transcribed it.
    assert any(e["type"] == "learner_said" for e in trace), "Gemini never transcribed it"
