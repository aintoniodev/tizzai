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


@dataclass
class ScriptedLearner:
    """What the learner does, in order; each step comes after the tutor's previous reply.

    The learner first draws each mark in ``annotates`` (Excalidraw elements, as a
    device sends them), then says each utterance in ``says``.
    """

    says: list[str] = field(default_factory=list)
    annotates: list[dict] = field(default_factory=list)


@dataclass
class LearnerSpeech(DataFrame):
    """Test-only: the learner speaks into the microphone."""

    text: str = ""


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
        each ``ask`` waits for the learner before going on.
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
                TranscriptionFrame(frame.text, user_id="learner", timestamp=""),
                FrameDirection.UPSTREAM,
            )
            self._start_reply()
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

    def _start_reply(self) -> None:
        if self._replies is None:
            self._replies = _steps_of(self.instructions or "")
        reply = self._replies.pop(0) if self._replies else []
        self._reply_task = self.create_task(self._play(reply))

    async def _play(self, reply: list[Say | Call]) -> None:
        try:
            await self._play_steps(reply)
        finally:
            self._reply_task = None
            self.turns_done.put_nowait(None)

    async def _play_steps(self, reply: list[Say | Call]) -> None:
        if reply:
            await self.push_frame(LLMFullResponseStartFrame())
            await self.push_frame(TTSStartedFrame())
            for step in reply:
                if isinstance(step, Call):
                    self._calls += 1
                    await self.run_function_calls(
                        [
                            FunctionCallFromLLM(
                                function_name=step.name,
                                tool_call_id=f"call-{self._calls}",
                                arguments=step.arguments,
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
    r'^\d+\. (?:call (?P<tool>\w+) with (?P<arg>\w+) "(?P<value>[^"]*)"'
    r'|say: "(?P<say>.*)"|ask: "(?P<ask>.*)")$',
    re.MULTILINE,
)


def _steps_of(instructions: str) -> list[list[Say | Call]]:
    """The replies an obedient tutor gives: the numbered steps, cut after each "ask"."""
    replies: list[list[Say | Call]] = [[]]
    for step in _STEP.finditer(instructions):
        if step["tool"]:
            replies[-1].append(Call(step["tool"], {step["arg"]: step["value"]}))
        else:
            replies[-1].append(say(step["say"] or step["ask"]))
            if step["ask"] is not None:
                replies.append([])
    return [reply for reply in replies if reply]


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
        for text in learner.says:
            await worker.queue_frame(LearnerSpeech(text))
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
