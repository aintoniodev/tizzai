"""Run a whole session headless: a scripted fake speech-to-speech service and a scripted learner.

No network, no screen. The fake behaves like Gemini Live from the pipeline's point
of view: it pushes the tutor's words as transcription chunks, calls the tutor's
tools through Pipecat's function-calling path, pushes the learner's words upstream
as a transcription, and stops its reply on an interruption. Its voice is real
audio played by a real Pipecat output transport, so the tutor's speaking frames
come from Pipecat itself.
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
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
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
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame
from pipecat.services.llm_service import FunctionCallFromLLM, LLMService
from pipecat.services.settings import LLMSettings
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from tizzai import tutor
from tizzai.config import FREE_TIER_MODELS, Config
from tizzai.gemini import gemini_live
from tizzai.host import SessionHost
from tizzai.lesson import Lesson
from tizzai.session import Session, SpeechGate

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


@dataclass(frozen=True)
class Interrupt:
    utterance: Utterance
    during: str
    seconds: float


def interrupt(text: str | Utterance, *, during: str, seconds: float = 0.4) -> Interrupt:
    """The learner starts speaking as the tutor starts the sentence that begins with
    ``during``, and speaks for ``seconds``.

    The fake notices the learner a little later (``detect_seconds``) and cuts that
    sentence off, so it must last longer than that after its first words. Tied to
    a sentence rather than to a time, the cut falls in the same place however
    loaded the machine is. A :func:`skip` or :func:`go_back` said this way moves
    the lesson instead of being answered.
    """
    utterance = text if isinstance(text, Utterance) else Utterance(text)
    return Interrupt(utterance, during, seconds)


@dataclass(frozen=True)
class Press:
    button: str
    after: float


def press(button: str, *, after: float) -> Press:
    """The learner presses a board button (``pause`` or ``resume``) ``after`` seconds on."""
    return Press(button, after)


@dataclass
class ScriptedLearner:
    """What the learner does, in order.

    The learner first draws each mark in ``annotates`` (Excalidraw elements, as a
    device sends them), each after the tutor's previous reply, then says each
    utterance in ``says``. A plain string is an answer that hits the idea. A plain
    utterance comes after the tutor's previous reply ends. An :func:`interrupt`
    comes while the tutor is still speaking, and so may a :func:`press`.
    """

    says: list[str | Utterance | Interrupt | Press] = field(default_factory=list)
    annotates: list[dict] = field(default_factory=list)


@dataclass
class LearnerSpeech(DataFrame):
    """Test-only: the learner speaks into the microphone for ``seconds``."""

    utterance: Utterance = field(default_factory=lambda: Utterance(""))
    seconds: float = 0.0
    cut_in: "_CutIn | None" = None  # set when the learner cuts into a sentence


@dataclass(frozen=True)
class _CutIn:
    """The learner cuts into the sentence that begins with ``sentence``.

    The fake holds that sentence after its first words until the learner has
    started, and the learner starts once the tutor's voice is playing. So the
    learner starts while the tutor is heard, and the rest of the sentence lasts
    from then on: the fake notices the learner and cuts in that sentence however
    slow the machine is.
    """

    sentence: str
    saying: asyncio.Future  # the tutor has started the sentence
    spoke: asyncio.Future  # the learner has started speaking


@dataclass
class _Traced(DataFrame):
    """Test-only: follows what the fake pushed; once the trace has seen it, so has the rest.

    The session writes a tool call the moment the fake makes it, but the tutor's
    words only once they pass the speech gate, a few processors on, and the
    learner's once the trace observer gets to them, from a queue. Under load
    those lags outgrow the fake's pauses and put its next call before words it
    said first.
    """

    seen: asyncio.Future | None = None


class _TracedTap(BaseObserver):
    """The session's observers, on one queue, telling the fake when they have seen its words.

    A :class:`_Traced` frame comes after the words the fake pushed before it, so
    once it has gone through the observers, those words are in the trace: the
    tutor's when the speech gate lets the frame out (the gate writes them as it
    passes them), the learner's when the fake first pushes it upstream.
    """

    def __init__(self, observers: list[BaseObserver]) -> None:
        super().__init__()
        self._observers = observers

    async def setup(self, task_manager) -> None:
        await super().setup(task_manager)
        for observer in self._observers:
            await observer.setup(task_manager)

    async def cleanup(self) -> None:
        for observer in self._observers:
            await observer.cleanup()
        await super().cleanup()

    async def on_pipeline_started(self) -> None:
        for observer in self._observers:
            await observer.on_pipeline_started()

    async def on_processor_setup(self, data) -> None:
        for observer in self._observers:
            await observer.on_processor_setup(data)

    async def on_process_frame(self, data) -> None:
        for observer in self._observers:
            await observer.on_process_frame(data)

    async def on_push_frame(self, data: FramePushed) -> None:
        for observer in self._observers:
            if data.first_push or observer.observe_every_push:
                await observer.on_push_frame(data)
        frame = data.frame
        if isinstance(frame, _Traced) and not frame.seen.done():
            if data.direction == FrameDirection.UPSTREAM or isinstance(data.source, SpeechGate):
                frame.seen.set_result(None)


@dataclass(frozen=True)
class _Missed:
    """The obedient fake calls the tool for a missed answer and does the steps it returns."""


class FakeTutor(LLMService):
    """A scripted speech-to-speech service.

    ``replies`` is a list of replies; each reply is a list of :func:`say` and
    :func:`draw` steps. The first reply starts when the session starts the lesson;
    each later one when the learner speaks, or when the session tells the tutor
    something it should answer (a learner's mark on the board; see ``notes``).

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
        going on. When the learner misses a check question it calls the tool for a
        missed answer and does the steps the result gives it. When the learner asks
        to skip or go back, it goes to that segment, as the learner asked.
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
        # Every message the session appended to the conversation: board notes, question notes.
        self.notes: list[str] = []
        # The result of each of its tool calls, by tool name, in order.
        self.results: list[tuple[str, dict]] = []
        self._steps: list[Say | Call] | None = None  # the obedient fake's steps
        self._next_step = 0
        self._segment: str | None = None
        self._learner_asked = False  # the next go_to_segment is one the learner asked for
        self._results: dict[str, asyncio.Future] = {}
        self._cut_ins: list[_CutIn] = []
        self._voice_on = asyncio.Event()  # the device is playing the tutor's voice
        self._told = asyncio.Event()  # the session has told the tutor something
        self._reply_task: asyncio.Task | None = None
        self._left: list[Say | Call | _Missed] = []  # the reply in progress, steps not done yet
        self._cut: list[Say | Call | _Missed] | None = None  # what an interruption cut, to resume
        self._cut_by_learner = False
        self._sentence_seconds = 0.05  # for the obedient fake's sentences
        self._started = False
        self._calls = 0
        self.turns_done: asyncio.Queue[None] = asyncio.Queue()
        # Set by run_headless_session, which taps the observers: each sentence and
        # each learner's words are in the trace before the fake goes on.
        self.waits_for_trace = False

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
            self._told.set()
            await self.push_frame(frame, direction)
            if frame.run_llm:
                # Gemini answers once nobody is talking; the fake answers at once.
                self._start_reply(self._resume_or_next())
        elif isinstance(frame, InterruptionFrame):
            await self._cancel_reply()
            await self.push_frame(frame, direction)
        else:
            if isinstance(frame, BotStartedSpeakingFrame):
                self._voice_on.set()
            elif isinstance(frame, BotStoppedSpeakingFrame):
                self._voice_on.clear()
            await self.push_frame(frame, direction)

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM):
        # Like Gemini Live, the fake hears the result of each of its tool calls.
        if isinstance(frame, FunctionCallResultFrame) and direction == FrameDirection.DOWNSTREAM:
            self.results.append((frame.function_name, frame.result))
            if waiting := self._results.pop(frame.tool_call_id, None):
                waiting.set_result(frame.result)
        await super().push_frame(frame, direction)

    def cut_in(self, sentence: str) -> _CutIn:
        """The learner will cut into the next sentence that begins with ``sentence``."""
        loop = asyncio.get_running_loop()
        cut_in = _CutIn(sentence, loop.create_future(), loop.create_future())
        self._cut_ins.append(cut_in)
        return cut_in

    async def _hear(self, speech: LearnerSpeech) -> None:
        if cut_in := speech.cut_in:
            await cut_in.saying
            await self._voice_on.wait()
        # The microphone's voice detection marks when the learner starts and stops.
        await self.broadcast_frame(VADUserStartedSpeakingFrame)
        if cut_in:
            cut_in.spoke.set_result(None)
        heard = asyncio.get_running_loop().time()
        if self._reply_task:
            await asyncio.sleep(self._detect_seconds)
            if self._reply_task:  # still replying: the learner cuts it off
                self._told.clear()
                await self._cancel_reply()
                self._cut_by_learner = True
                await self.broadcast_interruption()
                # The learner is still speaking when the session takes the cut and
                # tells the tutor what the question is about, however late the cut
                # came on a busy machine.
                await self._told.wait()
        rest = speech.seconds - (asyncio.get_running_loop().time() - heard)
        await asyncio.sleep(max(rest, 0))
        await self.broadcast_frame(VADUserStoppedSpeakingFrame)
        utterance = speech.utterance
        await self.push_frame(
            TranscriptionFrame(utterance.text, user_id="learner", timestamp=""),
            FrameDirection.UPSTREAM,
        )
        await self._traced(FrameDirection.UPSTREAM)
        await asyncio.sleep(self._answer_seconds)
        if self._cut is not None and self._cut_by_learner:
            if utterance.intent in ("skip", "go_back"):
                # The learner asked to move: the cut reply is dropped, not resumed.
                self._cut = None
                reply = self._next_reply(utterance)
            else:
                reply = (self._answers.pop(0) if self._answers else []) + self._resume_or_next()
        else:
            reply = self._next_reply(utterance)
        self._start_reply(reply)

    async def _cancel_reply(self) -> None:
        if self._reply_task:
            self._cut = list(self._left)
            self._cut_by_learner = False
            await self.cancel_task(self._reply_task)
            self._reply_task = None

    def _resume_or_next(self) -> list[Say | Call | _Missed]:
        if self._cut is not None:
            cut, self._cut = self._cut, None
            return cut
        return self._next_reply()

    def _next_reply(self, utterance: Utterance | None = None) -> list[Say | Call | _Missed]:
        if self._replies is not None:
            return self._replies.pop(0) if self._replies else []
        if self._steps is None:
            self._steps = _steps_in(self.instructions or "", self._sentence_seconds)
        if utterance and utterance.intent == "miss":
            return [_Missed()]
        if utterance and utterance.intent in ("skip", "go_back"):
            self._go_to(self._segment_asked_for(utterance))
        reply: list[Say | Call | _Missed] = []
        while self._next_step < len(self._steps):
            step = self._steps[self._next_step]
            self._next_step += 1
            reply.append(step)
            if isinstance(step, Ask):
                break
        return reply

    def _segment_asked_for(self, utterance: Utterance) -> str:
        order = [
            step.arguments["segment_id"]
            for step in self._steps or []
            if isinstance(step, Call) and step.name == tutor.GO_TO_SEGMENT
        ]
        if utterance.to:
            return utterance.to
        here = order.index(self._segment)
        return order[here + 1] if utterance.intent == "skip" else order[max(here - 1, 0)]

    def _go_to(self, segment_id: str) -> None:
        """Carry on from the step that begins a segment, as one the learner asked for."""
        for index, step in enumerate(self._steps or []):
            if (
                isinstance(step, Call)
                and step.name == tutor.GO_TO_SEGMENT
                and step.arguments["segment_id"] == segment_id
            ):
                self._next_step = index
                self._learner_asked = True
                return
        raise ValueError(f"the instructions never go to segment {segment_id!r}")

    def _start_reply(self, reply: list[Say | Call | _Missed]) -> None:
        self._left = list(reply)
        self._reply_task = self.create_task(self._play())

    async def _play(self) -> None:
        try:
            await self._play_steps()
            self._reply_task = None
            # The reply is over once the trace has all of it: what comes next (the
            # learner's words, a mark on the board) is recorded after it.
            await self._traced(FrameDirection.DOWNSTREAM)
        finally:
            if self._reply_task is asyncio.current_task():
                self._reply_task = None
            self.turns_done.put_nowait(None)

    async def _play_steps(self) -> None:
        if not self._left:
            return
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(TTSStartedFrame())
        while self._left:
            step = self._left[0]
            if isinstance(step, (Call, _Missed)):
                # The session records a call the moment it is made: first let the
                # trace take the words said before it.
                await self._traced(FrameDirection.DOWNSTREAM)
            if isinstance(step, _Missed):
                result = await self._call(tutor.ANSWER_MISSED, {"segment_id": self._segment})
                self._left[1:1] = _steps_in(result.get("steps", ""), self._sentence_seconds)
            elif isinstance(step, Call):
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
            self._left.pop(0)
        await self.push_frame(TTSStoppedFrame())
        await self.push_frame(LLMFullResponseEndFrame())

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

    async def _speak(self, step: Say) -> None:
        # Gemini Live sends the words in chunks of a few words, spaces included,
        # each with its audio.
        cut_in = next((c for c in self._cut_ins if step.text.startswith(c.sentence)), None)
        if cut_in:
            self._cut_ins.remove(cut_in)
        words = step.text.split(" ")
        chunks = [" ".join(words[i : i + 3]) for i in range(0, len(words), 3)]
        seconds = step.seconds / len(chunks)
        for i, chunk in enumerate(chunks):
            text = chunk if i == 0 else " " + chunk
            frame = TTSTextFrame(text, text_type="sentence")
            frame.includes_inter_frame_spaces = True
            await self.push_frame(frame)
            await self.push_frame(_voice(seconds))
            if cut_in and i == 0:
                cut_in.saying.set_result(None)
                await cut_in.spoke
            await asyncio.sleep(seconds)

    async def _traced(self, direction: FrameDirection) -> None:
        """Wait until the trace has what the fake pushed ``direction`` so far."""
        if not self.waits_for_trace:
            return
        seen = asyncio.get_running_loop().create_future()
        await self.push_frame(_Traced(seen=seen), direction)
        await seen


SAMPLE_RATE = 16000


def _voice(seconds: float) -> TTSAudioRawFrame:
    return TTSAudioRawFrame(
        audio=b"\x01\x00" * int(SAMPLE_RATE * seconds), sample_rate=SAMPLE_RATE, num_channels=1
    )


_STEP = re.compile(
    r'^\d+\. (?:call (?P<tool>\w+)(?: with (?P<arg>\w+) "(?P<value>[^"]*)")?'
    r'|say: "(?P<say>.*)"|ask: "(?P<ask>.*)")$',
    re.MULTILINE,
)


@dataclass(frozen=True)
class Ask(Say):
    """The tutor asks a check question, then waits for the learner."""


def _steps_in(text: str, seconds: float = 0.05) -> list[Say | Call]:
    """The numbered steps in a text of the tutor's: its instructions, or a tool's result."""
    steps: list[Say | Call] = []
    for step in _STEP.finditer(text):
        if step["tool"]:
            arguments = {step["arg"]: step["value"]} if step["arg"] else {}
            steps.append(Call(step["tool"], arguments))
        elif step["ask"] is not None:
            steps.append(Ask(step["ask"], seconds))
        else:
            steps.append(say(step["say"], seconds))
    return steps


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
        # Seconds of the tutor's voice played while the learner was speaking.
        self.voice_over_learner = 0.0
        self._learner_speaking = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._learner_speaking = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._learner_speaking = False
        await super().process_frame(frame, direction)

    async def start(self, frame: StartFrame) -> None:
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def send_message(self, frame) -> None:
        self.messages.append(frame.message)

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        seconds = len(frame.audio) / (frame.sample_rate * 2 * frame.num_channels)
        if self._learner_speaking:
            self.voice_over_learner += seconds
        await asyncio.sleep(seconds)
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
    tutor_service.waits_for_trace = True
    device = HeadlessDevice()
    pipeline: Pipeline = session.pipeline(tutor_service, transport_out=device)
    worker = PipelineWorker(
        pipeline, observers=[_TracedTap(session.observers())], cancel_on_idle_timeout=False
    )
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

        for element in learner.annotates:
            while replies:
                await reply_ended()
            await session.annotate(element, device="headless")
            replies += 1
        for said in learner.says:
            if isinstance(said, Interrupt):
                # Into the reply in progress, which the interruption ends; the answer follows.
                cut_in = tutor_service.cut_in(said.during)
                await worker.queue_frame(LearnerSpeech(said.utterance, said.seconds, cut_in))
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
                utterance = said if isinstance(said, Utterance) else Utterance(said)
                await worker.queue_frame(LearnerSpeech(utterance))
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

    def __init__(self, steps: list[Step], played: asyncio.Event, settle) -> None:
        self._steps = list(steps)
        self._settle = settle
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
                # The words sent before the drop reached the learner before it.
                await self._settle()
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


async def _settled() -> None:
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
        # Set by the harness: waits until the trace has what the session got so far.
        self.settle = _settled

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
        connection = _FakeLiveConnection(
            steps, self.played if last else asyncio.Event(), lambda: self.settle()
        )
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
        observers=[_TracedTap(session.observers())],
        cancel_on_idle_timeout=False,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    async def settled() -> None:
        # Queued at the top of the pipeline, it passes the service after the words
        # the service has pushed so far.
        seen = asyncio.get_running_loop().create_future()
        await worker.queue_frame(_Traced(seen=seen))
        await seen

    gemini.settle = settled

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
