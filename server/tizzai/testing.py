"""Run a whole session headless: a scripted fake speech-to-speech service and a scripted learner.

No network, no screen. The fake behaves like Gemini Live from the pipeline's point
of view: it pushes the tutor's words as transcription chunks, calls the tutor's
tools through Pipecat's function-calling path, pushes the learner's words upstream
as a transcription, and stops its reply on an interruption.
"""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from pipecat.frames.frames import (
    DataFrame,
    EndFrame,
    Frame,
    FunctionCallResultFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMServiceMetadataFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import FunctionCallFromLLM, LLMService
from pipecat.services.settings import LLMSettings
from pipecat.workers.runner import WorkerRunner

from tizzai import tutor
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
    """What the learner says, in order; each utterance comes after the tutor's previous reply.

    A plain string is an answer that hits the idea.
    """

    says: list[str | Utterance] = field(default_factory=list)


@dataclass
class LearnerSpeech(DataFrame):
    """Test-only: the learner speaks into the microphone."""

    utterance: Utterance = field(default_factory=lambda: Utterance(""))


class FakeTutor(LLMService):
    """A scripted speech-to-speech service.

    ``replies`` is a list of replies; each reply is a list of :func:`say` and
    :func:`draw` steps. The first reply starts when the session starts the lesson;
    each later one when the learner speaks.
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
