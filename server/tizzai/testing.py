"""Run a whole session headless: a scripted fake speech-to-speech service and a scripted learner.

No network, no screen. The fake behaves like Gemini Live from the pipeline's point
of view: it pushes the tutor's words as transcription chunks, calls the tutor's
tools through Pipecat's function-calling path, pushes the learner's words upstream
as a transcription, and stops its reply on an interruption.
"""

import asyncio
import contextlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from google.genai import errors as genai_errors
from google.genai.types import (
    FunctionCall,
    LiveConnectConfig,
    LiveServerContent,
    LiveServerGoAway,
    LiveServerMessage,
    LiveServerSessionResumptionUpdate,
    LiveServerToolCall,
    Transcription,
)
from pipecat.frames.frames import (
    DataFrame,
    EndFrame,
    Frame,
    FunctionCallResultFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMServiceMetadataFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import FunctionCallFromLLM, LLMService
from pipecat.services.settings import LLMSettings
from pipecat.workers.runner import WorkerRunner

from tizzai import tutor
from tizzai.config import FREE_TIER_MODELS, Config
from tizzai.gemini import gemini_live
from tizzai.host import SessionHost
from tizzai.lesson import Lesson
from tizzai.session import Session

FAKE_MODEL = "fake-s2s"


@dataclass(frozen=True)
class Say:
    text: str
    seconds: float


@dataclass(frozen=True)
class Call:
    name: str
    arguments: dict


def say(text: str, seconds: float = 0.05) -> Say:
    """The tutor says a sentence; its audio lasts ``seconds``."""
    return Say(text, seconds)


def draw(shape_id: str) -> Call:
    """The tutor calls the draw tool for a shape."""
    return Call(tutor.DRAW_SHAPE, {"shape_id": shape_id})


def signal(shape_id: str, mark: str = "circle") -> Call:
    """The tutor puts a signal on a shape."""
    return Call(tutor.SIGNAL_SHAPE, {"shape_id": shape_id, "mark": mark})


def clear_signal() -> Call:
    """The tutor takes the signal off the board."""
    return Call(tutor.CLEAR_SIGNAL, {})


def cross_out(shape_id: str) -> Call:
    """The tutor crosses out a shape."""
    return Call(tutor.CROSS_OUT, {"shape_id": shape_id})


def connect(from_id: str, to_id: str, label: str | None = None) -> Call:
    """The tutor draws an arrow between two shapes."""
    arguments = {"from_shape_id": from_id, "to_shape_id": to_id}
    if label:
        arguments["label"] = label
    return Call(tutor.CONNECT_SHAPES, arguments)


def move_view(shape_id: str) -> Call:
    """The tutor brings a shape into view."""
    return Call(tutor.MOVE_VIEW, {"shape_id": shape_id})


@dataclass(frozen=True)
class Utterance:
    """Something the learner says, and what it means for a tutor that follows the lesson.

    ``intent`` stands in for the judgement Gemini Live makes on the learner's words:
    ``answer`` (an answer that hits the idea, or anything else that lets the lesson go
    on), ``miss`` (an answer that misses the check question's idea), ``skip`` (skip
    this segment) or ``go_back`` (to segment ``to``, or else to the one before).
    """

    text: str
    intent: str = "answer"
    to: str | None = None


def miss(text: str) -> Utterance:
    """The learner answers a check question and misses its idea."""
    return Utterance(text, "miss")


def skip(text: str) -> Utterance:
    """The learner asks to skip the segment the tutor is giving."""
    return Utterance(text, "skip")


def go_back(text: str, to: str | None = None) -> Utterance:
    """The learner asks to go back to segment ``to``, or else to the one before."""
    return Utterance(text, "go_back", to)


@dataclass
class ScriptedLearner:
    """What the learner does, in order; each step comes after the tutor's previous reply.

    The learner first draws each mark in ``annotates`` (Excalidraw elements, as a
    device sends them), then says each utterance in ``says``. A plain string is an
    answer that hits the idea.
    """

    says: list[str | Utterance] = field(default_factory=list)
    annotates: list[dict] = field(default_factory=list)


@dataclass
class LearnerSpeech(DataFrame):
    """Test-only: the learner speaks into the microphone."""

    utterance: Utterance = field(default_factory=lambda: Utterance(""))


class FakeTutor(LLMService):
    """A scripted speech-to-speech service.

    ``replies`` is a list of replies; each reply is a list of :func:`say` and
    :func:`draw` steps. The first reply starts when the session starts the lesson;
    each later one when the learner speaks, or when the session tells the tutor
    something it should answer (a learner's mark on the board; see ``heard``).
    """

    @classmethod
    def obedient(cls, **kwargs) -> "FakeTutor":
        """A fake that follows the numbered steps of the instructions the session gives it.

        It says each ``say`` and ``ask`` step, calls each ``call`` step, and after
        each ``ask`` waits for the learner before going on. When the learner misses
        a check question it calls the tool for a missed answer and does the steps
        the result gives it.
        """
        return cls(replies=None, **kwargs)

    def __init__(self, replies: list[list[Say | Call]] | None, **kwargs) -> None:
        super().__init__(
            settings=LLMSettings(
                model=FAKE_MODEL,
                system_instruction=None,
                temperature=None,
                max_tokens=None,
                top_p=None,
                top_k=None,
                frequency_penalty=None,
                presence_penalty=None,
                seed=None,
                filter_incomplete_user_turns=None,
                user_turn_completion_config=None,
            ),
            **kwargs,
        )
        self._replies = None if replies is None else list(replies)
        self.instructions: str | None = None  # set by the session, as Gemini Live's settings are
        self._steps: list[Say | Call] | None = None  # the obedient fake's steps
        self._next_step = 0
        self._segment: str | None = None
        self._learner_asked = False  # the next go_to_segment is one the learner asked for
        self._results: dict[str, asyncio.Future] = {}
        self._reply_task: asyncio.Task | None = None
        self._started = False
        self._calls = 0
        self.turns_done: asyncio.Queue[None] = asyncio.Queue()
        # Every message the session appended to the conversation, such as board notes.
        self.heard: list[str] = []

    def service_metadata_frame(self) -> LLMServiceMetadataFrame:
        # Like Gemini Live: a realtime service that detects the learner's turns
        # itself, so the context aggregators do not run turn detection of their own.
        return LLMServiceMetadataFrame(service_name=self.name, is_realtime_service=True)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            # Like Gemini Live, only the first context starts a reply.
            if not self._started:
                self._started = True
                self._start_reply()
        elif isinstance(frame, LearnerSpeech):
            await self.push_frame(
                TranscriptionFrame(frame.utterance.text, user_id="learner", timestamp=""),
                FrameDirection.UPSTREAM,
            )
            self._start_reply(frame.utterance)
        elif isinstance(frame, LLMMessagesAppendFrame):
            self.heard += [str(m.get("content", "")) for m in frame.messages]
            await self.push_frame(frame, direction)
            if frame.run_llm:
                # Gemini answers once nobody is talking; the fake answers at once.
                self._start_reply()
        elif isinstance(frame, InterruptionFrame):
            if self._reply_task:
                await self.cancel_task(self._reply_task)
                self._reply_task = None
            await self.push_frame(frame, direction)
        else:
            await self.push_frame(frame, direction)

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM):
        # Like Gemini Live, the fake hears the result of each of its tool calls.
        if isinstance(frame, FunctionCallResultFrame) and direction == FrameDirection.DOWNSTREAM:
            if waiting := self._results.pop(frame.tool_call_id, None):
                waiting.set_result(frame.result)
        await super().push_frame(frame, direction)

    def _start_reply(self, utterance: Utterance | None = None) -> None:
        self._reply_task = self.create_task(self._play(utterance))

    async def _play(self, utterance: Utterance | None) -> None:
        try:
            if self._replies is not None:
                await self._play_steps(self._replies.pop(0) if self._replies else [])
            else:
                await self._obey(utterance)
        finally:
            self._reply_task = None
            self.turns_done.put_nowait(None)

    async def _obey(self, utterance: Utterance | None) -> None:
        if self._steps is None:
            self._steps = _steps_in(self.instructions or "")
        if utterance and utterance.intent == "miss":
            result = await self._call(tutor.ANSWER_MISSED, {"segment_id": self._segment})
            await self._play_steps(_steps_in(result.get("steps", "")))
            return
        if utterance and utterance.intent in ("skip", "go_back"):
            self._go_to(self._segment_asked_for(utterance))
        reply = []
        while self._next_step < len(self._steps):
            step = self._steps[self._next_step]
            self._next_step += 1
            reply.append(step)
            if isinstance(step, Ask):
                break
        await self._play_steps(reply)

    def _segment_asked_for(self, utterance: Utterance) -> str:
        order = [
            step.arguments["segment_id"]
            for step in self._steps
            if isinstance(step, Call) and step.name == tutor.GO_TO_SEGMENT
        ]
        if utterance.to:
            return utterance.to
        here = order.index(self._segment)
        return order[here + 1] if utterance.intent == "skip" else order[max(here - 1, 0)]

    def _go_to(self, segment_id: str) -> None:
        """Carry on from the step that begins a segment, as one the learner asked for."""
        for index, step in enumerate(self._steps):
            if (
                isinstance(step, Call)
                and step.name == tutor.GO_TO_SEGMENT
                and step.arguments["segment_id"] == segment_id
            ):
                self._next_step = index
                self._learner_asked = True
                return
        raise ValueError(f"the instructions never go to segment {segment_id!r}")

    async def _call(self, name: str, arguments: dict):
        """Call a tool and wait for its result."""
        self._calls += 1
        tool_call_id = f"call-{self._calls}"
        self._results[tool_call_id] = asyncio.get_running_loop().create_future()
        await self.run_function_calls(
            [
                FunctionCallFromLLM(
                    function_name=name,
                    tool_call_id=tool_call_id,
                    arguments=arguments,
                    context=LLMContext(),
                )
            ]
        )
        return await self._results[tool_call_id]

    async def _play_steps(self, reply: list[Say | Call]) -> None:
        if reply:
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(TTSStartedFrame())
            for step in reply:
                if isinstance(step, Call):
                    arguments = dict(step.arguments)
                    if step.name == tutor.GO_TO_SEGMENT:
                        self._segment = arguments["segment_id"]
                        if self._learner_asked:
                            arguments["learner_asked"] = True
                            self._learner_asked = False
                    self._calls += 1
                    await self.run_function_calls(
                        [
                            FunctionCallFromLLM(
                                function_name=step.name,
                                tool_call_id=f"call-{self._calls}",
                                arguments=arguments,
                                context=LLMContext(),
                            )
                        ]
                    )
                else:
                    await self._speak(step)
            await self.push_frame(TTSStoppedFrame())
            await self.push_frame(LLMFullResponseEndFrame())

    async def _speak(self, step: Say) -> None:
        # Gemini Live sends the words in chunks of a few words, spaces included.
        words = step.text.split(" ")
        chunks = [" ".join(words[i : i + 3]) for i in range(0, len(words), 3)]
        for i, chunk in enumerate(chunks):
            text = chunk if i == 0 else " " + chunk
            frame = TTSTextFrame(text, text_type="sentence")
            frame.includes_inter_frame_spaces = True
            await self.push_frame(frame)
            await asyncio.sleep(step.seconds / len(chunks))


_STEP = re.compile(
    r'^\d+\. (?:call (?P<tool>\w+)(?: with (?P<arg>\w+) "(?P<value>[^"]*)")?'
    r'|say: "(?P<say>.*)"|ask: "(?P<ask>.*)")$',
    re.MULTILINE,
)


@dataclass(frozen=True)
class Ask(Say):
    """The tutor asks a check question, then waits for the learner."""


def _steps_in(text: str) -> list[Say | Call]:
    """The numbered steps in a text of the tutor's: its instructions, or a tool's result."""
    steps: list[Say | Call] = []
    for step in _STEP.finditer(text):
        if step["tool"]:
            arguments = {step["arg"]: step["value"]} if step["arg"] else {}
            steps.append(Call(step["tool"], arguments))
        elif step["ask"] is not None:
            steps.append(Ask(step["ask"], 0.05))
        else:
            steps.append(say(step["say"]))
    return steps


class HeadlessDevice(FrameProcessor):
    """Stands in for the browser: keeps the RTVI messages the session sends to devices."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[dict] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            self.messages.append(frame.message)
        await self.push_frame(frame, direction)

    def board_ops(self) -> list[dict]:
        return [
            m["data"]
            for m in self.messages
            if m.get("type") == "server-message" and m.get("data", {}).get("type") == "board-op"
        ]


@dataclass
class HeadlessResult:
    trace_path: Path
    device: HeadlessDevice


async def run_headless_session(
    lesson: Lesson | Path,
    tutor_service: FakeTutor,
    learner: ScriptedLearner,
    *,
    trace_dir: Path,
    turn_timeout: float = 10.0,
) -> HeadlessResult:
    """Run one whole session of ``lesson`` (loaded, or its file) and return where its trace is.

    Raises :class:`~tizzai.session.SessionRefused` for a broken lesson file.
    """
    session = Session(lesson, trace_dir=trace_dir, model=FAKE_MODEL)
    tutor_service.instructions = session.instructions()
    device = HeadlessDevice()
    pipeline: Pipeline = session.pipeline(tutor_service, transport_out=device)
    worker = PipelineWorker(pipeline, observers=session.observers(), cancel_on_idle_timeout=False)
    started = asyncio.Event()

    @worker.event_handler("on_pipeline_started")
    async def _started(worker, frame):
        started.set()

    async def drive() -> None:
        await asyncio.wait_for(started.wait(), timeout=turn_timeout)
        await session.start(worker)
        await asyncio.wait_for(tutor_service.turns_done.get(), timeout=turn_timeout)
        for element in learner.annotates:
            await session.annotate(element, device="headless")
            await asyncio.wait_for(tutor_service.turns_done.get(), timeout=turn_timeout)
        for said in learner.says:
            utterance = said if isinstance(said, Utterance) else Utterance(said)
            await worker.queue_frame(LearnerSpeech(utterance))
            await asyncio.wait_for(tutor_service.turns_done.get(), timeout=turn_timeout)
        await worker.queue_frame(EndFrame())

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    try:
        await drive()
        await asyncio.wait_for(running, timeout=turn_timeout)
    except BaseException:
        await runner.cancel()
        running.cancel()
        raise
    finally:
        session.end()
    return HeadlessResult(trace_path=session.trace_path, device=device)


# --- A fake Gemini Live server, for the real Gemini Live service -----------------
#
# The fake below stands in for google-genai's ``client.aio.live``, the way
# Pipecat's own Gemini Live tests do, so the session runs Tizzai's real Gemini
# Live service (parsing, tool calls, reconnection, resumption) with no network.

OFFLINE_MODEL = FREE_TIER_MODELS[0]


@dataclass(frozen=True)
class Drop:
    """The server drops the connection without warning."""


def drop() -> Drop:
    return Drop()


@dataclass(frozen=True)
class Pause:
    seconds: float


@dataclass(frozen=True)
class SpeaksUnasked:
    pass


def speaks_unasked() -> SpeaksUnasked:
    """From here on the tutor speaks on this connection without being asked."""
    return SpeaksUnasked()


def pause(seconds: float = 0.1) -> Pause:
    """The server sends nothing for ``seconds``, as while the tutor's audio plays."""
    return Pause(seconds)


def tutor_says(text: str) -> LiveServerMessage:
    """The tutor speaks; Gemini Live sends the transcription of its audio."""
    return LiveServerMessage(
        server_content=LiveServerContent(output_transcription=Transcription(text=text))
    )


def tutor_calls(name: str, **arguments) -> LiveServerMessage:
    """The tutor calls one of its tools."""
    call_id = f"{name}-{'-'.join(map(str, arguments.values()))}"
    return LiveServerMessage(
        tool_call=LiveServerToolCall(
            function_calls=[FunctionCall(id=call_id, name=name, args=arguments)]
        )
    )


def tutor_draws(shape_id: str) -> LiveServerMessage:
    """The tutor calls the draw tool for a shape."""
    return tutor_calls(tutor.DRAW_SHAPE, shape_id=shape_id)


def tutor_enters(segment_id: str) -> LiveServerMessage:
    """The tutor marks that a segment begins."""
    return tutor_calls(tutor.GO_TO_SEGMENT, segment_id=segment_id)


def turn_complete() -> LiveServerMessage:
    """The tutor's reply is over."""
    return LiveServerMessage(server_content=LiveServerContent(turn_complete=True))


def resumption_handle(handle: str) -> LiveServerMessage:
    """The server gives a handle to resume the session on a new connection."""
    return LiveServerMessage(
        session_resumption_update=LiveServerSessionResumptionUpdate(
            new_handle=handle, resumable=True
        )
    )


def going_away(seconds: float) -> LiveServerMessage:
    """The server says it will close the connection in ``seconds``."""
    return LiveServerMessage(go_away=LiveServerGoAway(time_left=f"{seconds}s"))


Step = LiveServerMessage | Drop | Pause | SpeaksUnasked


class _FakeLiveConnection:
    """One connection, played like a Gemini Live session.

    The tutor answers once per ask: its speech and tool calls wait until the
    client completes a turn, and play up to the next ``turn_complete``.
    Resumption handles and GoAway come anyway. A turn the client completes while
    the tutor is still speaking interrupts it: the session sends
    ``interrupted`` and drops the rest of the tutor's turn, as Gemini does.
    """

    def __init__(self, steps: list[Step], played: asyncio.Event) -> None:
        self._steps = list(steps)
        self._asked = asyncio.Event()
        self._in_turn = False
        self._barged_in = False
        self._played = played
        self.sent: list[dict] = []

    async def receive(self):
        while self._steps:
            if self._barged_in:
                self._barged_in = False
                self._drop_rest_of_turn()
                yield LiveServerMessage(server_content=LiveServerContent(interrupted=True))
                continue
            step = self._steps.pop(0)
            if isinstance(step, Drop):
                self._played.set()
                raise _connection_dropped()
            if isinstance(step, Pause):
                await asyncio.sleep(step.seconds)
                continue
            if isinstance(step, SpeaksUnasked):
                self._asked.set()
                continue
            if step.server_content or step.tool_call:
                await self._asked.wait()
                self._in_turn = True
            if step.server_content and step.server_content.turn_complete:
                self._in_turn = False
                self._asked.clear()
            yield step
        self._played.set()
        await asyncio.Event().wait()

    def _drop_rest_of_turn(self) -> None:
        while self._steps:
            step = self._steps.pop(0)
            if isinstance(step, LiveServerMessage) and step.server_content:
                if step.server_content.turn_complete:
                    break
        self._in_turn = False

    def _ask(self, *, blank: bool = False) -> None:
        if self._in_turn and not blank:
            self._barged_in = True
        self._asked.set()

    async def send_client_content(self, **kwargs) -> None:
        self.sent.append({"client_content": kwargs})
        if kwargs.get("turn_complete"):
            self._ask()

    async def send_realtime_input(self, **kwargs) -> None:
        text = kwargs.get("text")
        if text is not None:
            self.sent.append({"realtime_input": kwargs})
            # Pipecat sends a blank text to make Gemini 3.x run inference.
            self._ask(blank=not text.strip())

    async def send_tool_response(self, **kwargs) -> None:
        self.sent.append({"tool_response": kwargs})

    async def close(self) -> None:
        pass


def _connection_dropped() -> Exception:
    """What google-genai raises when the Live socket closes with an error."""
    try:
        genai_errors.APIError.raise_error(1011, "connection dropped", None)
    except genai_errors.APIError as e:
        return e
    raise AssertionError("APIError.raise_error did not raise")


class FakeGeminiLive:
    """Stands in for Gemini Live: one script of steps per connection, in order.

    The tutor's speech and tool calls on a connection wait until the client
    sends content, as a real session answers only when asked; resumption
    handles and GoAway come anyway. A connection with no steps left stays open.
    """

    def __init__(self, *connections: list[Step]) -> None:
        self._scripts = list(connections)
        self.configs: list[LiveConnectConfig] = []
        self.connections: list[_FakeLiveConnection] = []
        self.played = asyncio.Event()  # the last connection has played its steps
        self._played_each: list[asyncio.Event] = []

    async def connection_played(self, index: int) -> None:
        """Wait until connection ``index`` has been opened and has played its steps."""
        while len(self._played_each) <= index:
            await asyncio.sleep(0.01)
        await self._played_each[index].wait()

    def handles(self) -> list[str | None]:
        """The resumption handle each connection asked for."""
        return [c.session_resumption.handle if c.session_resumption else None for c in self.configs]

    def notes(self) -> list[list[str]]:
        """The text turns the client sent on each connection, in order."""
        return [
            [
                part["text"]
                for sent in connection.sent
                for turn in sent.get("client_content", {}).get("turns") or []
                if isinstance(turn, dict)
                for part in turn.get("parts", [])
                if "text" in part
            ]
            for connection in self.connections
        ]

    @contextlib.asynccontextmanager
    async def connect(self, *, model, config=None):
        index = len(self.configs)
        self.configs.append(config)
        steps = self._scripts[index] if index < len(self._scripts) else []
        last = index >= len(self._scripts) - 1
        connection = _FakeLiveConnection(steps, self.played if last else asyncio.Event())
        self._played_each.append(connection._played)
        self.connections.append(connection)
        if last and not steps:
            self.played.set()
        yield connection

    def client(self):
        return SimpleNamespace(aio=SimpleNamespace(live=self))


@dataclass
class OfflineLiveResult:
    trace_path: Path
    device: HeadlessDevice


async def run_offline_live_session(
    lesson: Lesson,
    gemini: FakeGeminiLive,
    *,
    trace_dir: Path,
    timeout: float = 10.0,
    settle: float = 0.3,
) -> OfflineLiveResult:
    """Run a session of ``lesson`` on the real Gemini Live service against ``gemini``.

    The session ends once the last connection has played its steps.
    """
    config = Config(
        api_key="offline",
        model=OFFLINE_MODEL,
        default_lesson=lesson.id,
        public_lessons=Path(),
        private_lessons=None,
        trace_dir=Path(trace_dir),
    )
    session = Session(lesson, trace_dir=trace_dir, model=config.model)
    service = gemini_live(config, session)
    service._client = gemini.client()  # private Pipecat attribute; pipecat-ai is pinned
    device = HeadlessDevice()
    worker = PipelineWorker(
        session.pipeline(service, transport_out=device),
        observers=session.observers(),
        cancel_on_idle_timeout=False,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    @worker.event_handler("on_pipeline_started")
    async def _started(worker, frame):
        await session.start(worker)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    try:
        played = asyncio.create_task(gemini.played.wait())
        await asyncio.wait({played, running}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        played.cancel()
        if not running.done():
            await asyncio.sleep(settle)
            await worker.queue_frame(EndFrame())
            await asyncio.wait_for(running, timeout=timeout)
    except BaseException:
        await runner.cancel()
        running.cancel()
        raise
    finally:
        session.end()
    return OfflineLiveResult(trace_path=session.trace_path, device=device)


async def run_offline_voice_switch(
    lesson: Lesson,
    gemini: FakeGeminiLive,
    *,
    devices: tuple[str, ...],
    trace_dir: Path,
    timeout: float = 10.0,
    settle: float = 0.3,
) -> OfflineLiveResult:
    """Run a session of ``lesson`` whose voice moves from device to device, in order.

    Each device takes the voice through the server's real :class:`SessionHost`, as
    ``host.voice_bot`` does, and gets its own pipeline and Gemini Live service on
    the shared session. A device takes the voice once the previous device's first
    connection has played its steps; the session ends once the last connection has.
    """
    config = Config(
        api_key="offline",
        model=OFFLINE_MODEL,
        default_lesson=lesson.id,
        public_lessons=Path(),
        private_lessons=None,
        trace_dir=Path(trace_dir),
    )
    host = SessionHost(lambda _: Session(lesson, trace_dir=trace_dir, model=config.model))
    session = host.session
    outputs: list[HeadlessDevice] = []

    async def voice(device: str) -> None:
        service = gemini_live(config, session)
        service._client = gemini.client()  # private Pipecat attribute; pipecat-ai is pinned
        outputs.append(HeadlessDevice())
        worker = PipelineWorker(
            session.pipeline(service, transport_out=outputs[-1]),
            observers=session.observers(),
            cancel_on_idle_timeout=False,
            processor_unusable_policy=ProcessorUnusablePolicy.END,
        )

        @worker.event_handler("on_pipeline_started")
        async def _started(worker, frame):
            await session.start(worker)

        runner = WorkerRunner(handle_sigint=False)
        await host.take_voice(device, runner)
        await runner.add_workers(worker)
        try:
            await runner.run()
        finally:
            host.release_voice(runner)

    voices: list[asyncio.Task] = []
    try:
        for device in devices:
            first_connection = len(gemini.configs)
            voices.append(asyncio.create_task(voice(device)))
            if device is not devices[-1]:
                await asyncio.wait_for(gemini.connection_played(first_connection), timeout)
                await asyncio.sleep(settle)
        await asyncio.wait_for(gemini.played.wait(), timeout)
        await asyncio.sleep(settle)
    finally:
        await host.end_session()
        await asyncio.wait_for(asyncio.gather(*voices, return_exceptions=True), timeout)
    return OfflineLiveResult(trace_path=session.trace_path, device=outputs[-1])
