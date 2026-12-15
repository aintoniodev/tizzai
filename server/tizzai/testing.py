"""Run a whole session headless: a scripted fake speech-to-speech service and a scripted learner.

No network, no screen. The fake behaves like Gemini Live from the pipeline's point
of view: it pushes the tutor's words as transcription chunks, calls the tutor's
tools through Pipecat's function-calling path, pushes the learner's words upstream
as a transcription, and stops its reply on an interruption. Its voice is real
audio played by a real Pipecat output transport, so the tutor's speaking frames
come from Pipecat itself.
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
    OutputAudioRawFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame
from pipecat.services.llm_service import FunctionCallFromLLM, LLMService
from pipecat.services.settings import LLMSettings
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import TransportParams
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


def go_to(segment_id: str) -> Call:
    """The tutor marks that a segment begins."""
    return Call(tutor.GO_TO_SEGMENT, {"segment_id": segment_id})


def pause_lesson() -> Call:
    """The tutor pauses the lesson, as the learner asked by voice."""
    return Call(tutor.PAUSE_LESSON, {})


def resume_lesson() -> Call:
    """The tutor resumes the lesson, as the learner asked by voice."""
    return Call(tutor.RESUME_LESSON, {})


def move_view(shape_id: str) -> Call:
    """The tutor brings a shape into view."""
    return Call(tutor.MOVE_VIEW, {"shape_id": shape_id})


@dataclass(frozen=True)
class Interrupt:
    text: str
    after: float
    seconds: float


def interrupt(text: str, *, after: float, seconds: float = 0.4) -> Interrupt:
    """The learner starts speaking ``after`` seconds into the tutor's reply, for ``seconds``."""
    return Interrupt(text, after, seconds)


@dataclass(frozen=True)
class Press:
    button: str
    after: float


def press(button: str, *, after: float) -> Press:
    """The learner presses a board button (``pause`` or ``resume``) ``after`` seconds on."""
    return Press(button, after)


@dataclass
class ScriptedLearner:
    """What the learner says, in order.

    A plain utterance comes after the tutor's previous reply ends. An
    :func:`interrupt` comes while the tutor is still speaking, and so may a
    :func:`press`.
    """

    says: list[str | Interrupt | Press] = field(default_factory=list)


@dataclass
class LearnerSpeech(DataFrame):
    """Test-only: the learner speaks into the microphone for ``seconds``."""

    text: str = ""
    seconds: float = 0.0


class FakeTutor(LLMService):
    """A scripted speech-to-speech service.

    ``replies`` is a list of replies; each reply is a list of :func:`say` and
    :func:`draw` steps. The first reply starts when the session starts the lesson;
    each later one when the learner speaks.

    Like Gemini Live, it notices the learner ``detect_seconds`` after they start
    speaking. If it is replying then, it cancels the reply (an interruption);
    once the learner stops it waits ``answer_seconds``, plays the next of
    ``answers``, and goes on with the steps the interruption cut, starting again
    from the step it cut.
    """

    @classmethod
    def obedient(cls, *, sentence_seconds: float = 0.05, **kwargs) -> "FakeTutor":
        """A fake that follows the numbered steps of the instructions the session gives it.

        It says each ``say`` and ``ask`` step, each in ``sentence_seconds``, calls
        each ``call`` step, and after each ``ask`` waits for the learner before
        going on.
        """
        tutor = cls(replies=None, **kwargs)
        tutor._sentence_seconds = sentence_seconds
        return tutor

    def __init__(
        self,
        replies: list[list[Say | Call]] | None,
        *,
        answers: list[list[Say | Call]] | None = None,
        detect_seconds: float = 0.1,
        answer_seconds: float = 0.2,
        **kwargs,
    ) -> None:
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
        self._answers = list(answers or [])
        self._detect_seconds = detect_seconds
        self._answer_seconds = answer_seconds
        self.instructions: str | None = None  # set by the session, as Gemini Live's settings are
        self.notes: list[str] = []  # what the session told it during the session
        self._reply_task: asyncio.Task | None = None
        self._left: list[Say | Call] = []  # the steps of the reply in progress not done yet
        self._cut: list[Say | Call] | None = None  # what an interruption cut, to resume
        self._cut_by_learner = False
        self._sentence_seconds = 0.05  # for the obedient fake's sentences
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
                self._start_reply(self._next_reply())
        elif isinstance(frame, LearnerSpeech):
            self.create_task(self._hear(frame))
        elif isinstance(frame, LLMMessagesAppendFrame):
            self.notes.extend(str(m.get("content", "")) for m in frame.messages)
            await self.push_frame(frame, direction)
            if frame.run_llm:
                self._start_reply(self._resume_or_next())
        elif isinstance(frame, InterruptionFrame):
            await self._cancel_reply()
            await self.push_frame(frame, direction)
        else:
            await self.push_frame(frame, direction)

    async def _hear(self, speech: LearnerSpeech) -> None:
        # The microphone's voice detection marks when the learner starts and stops.
        await self.broadcast_frame(VADUserStartedSpeakingFrame)
        heard = asyncio.get_running_loop().time()
        if self._reply_task:
            await asyncio.sleep(self._detect_seconds)
            if self._reply_task:  # still replying: the learner cuts it off
                await self._cancel_reply()
                self._cut_by_learner = True
                await self.broadcast_interruption()
        rest = speech.seconds - (asyncio.get_running_loop().time() - heard)
        await asyncio.sleep(max(rest, 0))
        await self.broadcast_frame(VADUserStoppedSpeakingFrame)
        await self.push_frame(
            TranscriptionFrame(speech.text, user_id="learner", timestamp=""),
            FrameDirection.UPSTREAM,
        )
        await asyncio.sleep(self._answer_seconds)
        if self._cut is not None and self._cut_by_learner:
            reply = (self._answers.pop(0) if self._answers else []) + self._resume_or_next()
        else:
            reply = self._next_reply()
        self._start_reply(reply)

    async def _cancel_reply(self) -> None:
        if self._reply_task:
            self._cut = list(self._left)
            self._cut_by_learner = False
            await self.cancel_task(self._reply_task)
            self._reply_task = None

    def _resume_or_next(self) -> list[Say | Call]:
        if self._cut is not None:
            cut, self._cut = self._cut, None
            return cut
        return self._next_reply()

    def _next_reply(self) -> list[Say | Call]:
        if self._replies is None:
            self._replies = _steps_of(self.instructions or "", self._sentence_seconds)
        return self._replies.pop(0) if self._replies else []

    def _start_reply(self, reply: list[Say | Call]) -> None:
        self._left = list(reply)
        self._reply_task = self.create_task(self._play())

    async def _play(self) -> None:
        try:
            await self._play_steps()
        finally:
            self._reply_task = None
            self.turns_done.put_nowait(None)

    async def _play_steps(self) -> None:
        if not self._left:
            return
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(TTSStartedFrame())
        while self._left:
            step = self._left[0]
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
            self._left.pop(0)
        await self.push_frame(TTSStoppedFrame())
        await self.push_frame(LLMFullResponseEndFrame())

    async def _speak(self, step: Say) -> None:
        # Gemini Live sends the words in chunks of a few words, spaces included,
        # each with its audio.
        words = step.text.split(" ")
        chunks = [" ".join(words[i : i + 3]) for i in range(0, len(words), 3)]
        seconds = step.seconds / len(chunks)
        for i, chunk in enumerate(chunks):
            text = chunk if i == 0 else " " + chunk
            frame = TTSTextFrame(text, text_type="sentence")
            frame.includes_inter_frame_spaces = True
            await self.push_frame(frame)
            await self.push_frame(_voice(seconds))
            await asyncio.sleep(seconds)


SAMPLE_RATE = 16000


def _voice(seconds: float) -> TTSAudioRawFrame:
    return TTSAudioRawFrame(
        audio=b"\x01\x00" * int(SAMPLE_RATE * seconds), sample_rate=SAMPLE_RATE, num_channels=1
    )


_STEP = re.compile(
    r'^\d+\. (?:call (?P<tool>\w+) with (?P<arg>\w+) "(?P<value>[^"]*)"'
    r'|say: "(?P<say>.*)"|ask: "(?P<ask>.*)")$',
    re.MULTILINE,
)


def _steps_of(instructions: str, seconds: float) -> list[list[Say | Call]]:
    """The replies an obedient tutor gives: the numbered steps, cut after each "ask"."""
    replies: list[list[Say | Call]] = [[]]
    for step in _STEP.finditer(instructions):
        if step["tool"]:
            replies[-1].append(Call(step["tool"], {step["arg"]: step["value"]}))
        else:
            replies[-1].append(say(step["say"] or step["ask"], seconds))
            if step["ask"] is not None:
                replies.append([])
    return [reply for reply in replies if reply]


class HeadlessDevice(BaseOutputTransport):
    """Stands in for the voice device: plays the tutor's audio in real time and keeps
    the RTVI messages the session sends to devices.

    It is a real Pipecat output transport, so the tutor's speaking frames and the
    way an interruption stops the audio are Pipecat's own.
    """

    def __init__(self) -> None:
        super().__init__(
            TransportParams(
                audio_out_enabled=True,
                audio_out_sample_rate=SAMPLE_RATE,
                audio_out_end_silence_secs=0,
            )
        )
        self.messages: list[dict] = []

    async def start(self, frame: StartFrame) -> None:
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def send_message(self, frame) -> None:
        self.messages.append(frame.message)

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        await asyncio.sleep(len(frame.audio) / (frame.sample_rate * 2 * frame.num_channels))
        return True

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
        replies = 1  # replies under way, still to end

        async def reply_ended() -> None:
            nonlocal replies
            if replies:
                await asyncio.wait_for(tutor_service.turns_done.get(), timeout=turn_timeout)
                replies -= 1

        for said in learner.says:
            if isinstance(said, Interrupt):
                # Into the reply in progress, which the interruption ends; the answer follows.
                await asyncio.sleep(said.after)
                await worker.queue_frame(LearnerSpeech(said.text, said.seconds))
                await reply_ended()
                replies += 1
            elif isinstance(said, Press):
                await asyncio.sleep(said.after)
                await worker.queue_frame(RTVIClientMessageFrame(msg_id="test", type=said.button))
                if said.button == "pause":
                    await reply_ended()  # the pause ends the reply in progress
                else:
                    replies += 1
            else:
                while replies:
                    await reply_ended()
                await worker.queue_frame(LearnerSpeech(said))
                replies += 1
        while replies:
            await reply_ended()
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
