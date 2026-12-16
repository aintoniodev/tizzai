"""The session server's core: one session of one lesson.

A session wires a speech-to-speech service to the tutor's tools, relays board
operations to the devices as RTVI server messages, and writes the trace. The same
:class:`Session` runs live (:mod:`tizzai.bot`, Gemini Live over SmallWebRTC) and
headless in tests (:mod:`tizzai.testing`, a scripted fake speech-to-speech service).
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pipecat.audio.vad.vad_analyzer import VADAnalyzer
from pipecat.frames.frames import (
    Frame,
    FunctionCallFromLLM,
    FunctionCallResultProperties,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMMessagesAppendFrame,
    LLMRunFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame, RTVIServerMessageFrame
from pipecat.services.base_llm_extension import BaseLLMExtension
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies

from tizzai import tutor
from tizzai.annotation import describe
from tizzai.board import Board, BoardError
from tizzai.lesson import (
    Lesson,
    LessonError,
    Segment,
    lesson_id,
    load_lesson,
    read_lesson_file,
)
from tizzai.markup import MarkupFilter, written_calls
from tizzai.quotes import quote_problems
from tizzai.trace import Trace, TraceObserver, TutorSentences

_PAUSE_TOOLS = (tutor.PAUSE_LESSON, tutor.RESUME_LESSON)


def _letters(text: str) -> str:
    """Only the letters and digits of a text, without case or accents."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if c.isalnum() and not unicodedata.combining(c))


class SessionRefused(Exception):
    """The session did not start: its lesson is broken. The trace says why."""

    def __init__(self, error: LessonError, trace_path: Path) -> None:
        super().__init__(str(error))
        self.problems = error.problems
        self.trace_path = trace_path


def _load_checked(path: Path) -> Lesson:
    """A lesson file, loaded once its cited quotes are found in its sources (#12)."""
    lesson = load_lesson(path)
    if problems := quote_problems(path, read_lesson_file(path)):
        raise LessonError(lesson.id, problems)
    return lesson


class Session:
    def __init__(self, lesson: Lesson | Path, *, trace_dir: Path, model: str) -> None:
        """A session of a lesson, given as its file or as a lesson already loaded.

        A broken lesson file, or one whose cited quote is not in its source, is
        refused before the session starts: the trace
        records ``session_refused`` with the checker's problems, and
        :class:`SessionRefused` is raised.
        """
        if isinstance(lesson, Lesson):
            self.trace = Trace.create(trace_dir, lesson.id)
        else:
            self.trace = Trace.create(trace_dir, lesson_id(lesson))
            try:
                lesson = _load_checked(lesson)
            except LessonError as error:
                self.trace.record("session_refused", lesson=error.lesson, problems=error.problems)
                self.trace.close()
                raise SessionRefused(error, self.trace.path) from error
        self.lesson = lesson
        self.board = Board(
            session=self.trace.path.stem,
            tutor_ids=(
                shape.id
                for segment in lesson.segments
                for shape in (*segment.shapes, *segment.another_way.shapes)
            ),
        )
        self.current_segment: Segment | None = None  # none until the tutor enters the first
        self._said = ""  # the tutor's words the learner heard in this visit to the segment
        self._misses: dict[str, int] = {}  # missed answers to each segment's check question
        self.learner_speaking = False  # as the local voice detection hears it
        # How many times the local voice detection has heard the learner start speaking,
        # and how many it had heard at each segment's latest missed answer.
        self.learner_turns = 0
        self._missed_at_turn: dict[str, int] = {}
        self.paused = False
        self.muted = False  # the tutor's speech does not reach the learner
        self.trace.record("session_started", lesson=lesson.id, model=model)
        self.context = LLMContext()
        # What each tool call did, by tool call id, until its handler tells the tutor.
        self._results: dict[str, dict] = {}
        self._started = False
        # The pipeline of the current voice connection; none while nobody has the voice.
        self._voice: PipelineWorker | None = None
        # The learner's latest annotation, as the tutor was told it (for anchored answers).
        self.latest_annotation: str | None = None
        self._latest_annotation_id: str | None = None
        # Shapes drawn from a draw call the tutor wrote as text, until it also calls the tool.
        self._drawn_from_markup: set[str] = set()

    @property
    def trace_path(self) -> Path:
        return self.trace.path

    def instructions(self) -> str:
        return tutor.instructions(self.lesson)

    def tools(self):
        return tutor.tools(self.lesson)

    def observers(self) -> list:
        return [TraceObserver(self.trace)]

    def pipeline(
        self,
        s2s: LLMService,
        *,
        transport_in: FrameProcessor | None = None,
        transport_out: FrameProcessor | None = None,
        vad: VADAnalyzer | None = None,
    ) -> Pipeline:
        """The session pipeline around a speech-to-speech service.

        ``vad`` detects locally when the learner starts and stops speaking, for the
        trace only. The speech-to-speech service decides the turns: it is what
        cancels the tutor's reply when the learner interrupts (Gemini Live's own
        voice detection), so the local detection never interrupts.
        """
        s2s.add_extension(BoardRelay(self))
        for name in (
            *tutor.BOARD_TOOLS,
            tutor.GO_TO_SEGMENT,
            tutor.ASK_CHECK_QUESTION,
            tutor.START_RECAP,
            *_PAUSE_TOOLS,
        ):
            s2s.register_function(name, self._tool_result, cancel_on_interruption=False)
        s2s.register_function(
            tutor.ANSWER_MISSED, self._answer_missed, cancel_on_interruption=False
        )
        user, assistant = LLMContextAggregatorPair(
            self.context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=vad,
                user_turn_strategies=ExternalUserTurnStrategies(enable_interruptions=False),
            ),
        )
        processors = [
            transport_in,
            user,
            s2s,
            ModelMarkup(self),
            SpeechGate(self),
            transport_out,
            assistant,
        ]
        return Pipeline([p for p in processors if p is not None])

    async def start(self, worker: PipelineWorker) -> None:
        """Start giving the lesson, or go on with it: a voice device is ready to hear the tutor.

        A session outlives its voice connections. When the voice moves to another
        device, a new pipeline starts on the same context, so the tutor goes on
        from where it stopped instead of starting over.
        """
        if self._started:
            content = (
                "The learner's voice now comes from another device. "
                "Go on with the lesson from where you stopped; do not start over."
            )
        else:
            content = "The learner is ready. Start the lesson now."
        self._started = True
        self._voice = worker
        self.context.add_message({"role": "developer", "content": content})
        await worker.queue_frames([LLMRunFrame()])

    def voice_ended(self, worker: PipelineWorker) -> None:
        """A voice connection's pipeline ended; the tutor hears nothing more through it."""
        if self._voice is worker:
            self._voice = None

    async def annotate(self, element: dict, device: str | None = None) -> dict:
        """The learner drew or changed a mark: it goes on the board, in the trace, to the tutor.

        Returns the board operation; raises BoardError for a mark the board cannot take.
        """
        op = self.board.annotate(element)
        mark = op["element"]
        seen = describe(mark, self.board.shapes.values())
        self.trace.record("board_op", op=op)
        self.trace.record(
            "annotation",
            device=device,
            id=mark["id"],
            kind=mark["type"],
            description=seen.sentence,
            encircles=seen.encircles,
            touches=seen.touches,
            points_at=seen.points_at,
            near=seen.near,
            text=seen.text,
        )
        self.latest_annotation = seen.sentence
        self._latest_annotation_id = mark["id"]
        await self.tell_tutor(tutor.board_note(seen.sentence), run=True, role="user")
        return op

    async def erase(self, annotation_id: str, device: str | None = None) -> dict:
        """The learner erased one of their marks: it leaves the board; the trace records it."""
        op = self.board.erase(annotation_id)
        self.trace.record("board_op", op=op)
        self.trace.record("annotation_removed", device=device, id=annotation_id)
        if annotation_id == self._latest_annotation_id:
            self.latest_annotation = self._latest_annotation_id = None
        return op

    def voice_device_changed(self, device: str | None) -> None:
        self.trace.record("voice_device", device=device)
        if device is None:
            self._voice = None

    async def press(self, button: str) -> None:
        """A device pressed the pause or resume button."""
        if self._voice is not None:
            # The voice pipeline's gate silences or wakes the tutor.
            await self._voice.queue_frame(RTVIClientMessageFrame(msg_id="board", type=button))
        elif button == PAUSE:
            self.pause("button")
        elif button == RESUME:
            self.resume("button")

    def end(self) -> None:
        self._end_segment()
        self.trace.record("session_ended")
        self.trace.close()

    def _end_segment(self) -> None:
        if self.current_segment:
            self.trace.record("segment_ended", segment=self.current_segment.id)
            self.current_segment = None

    def go_to_segment(self, segment_id: str, *, learner_asked: bool = False) -> bool:
        """Move the session to a segment: the current one ends and this one starts.

        ``learner_asked`` marks a move the learner asked for, to skip a segment or go
        back to an earlier one; the trace records it on both marks.
        """
        segment = next((s for s in self.lesson.segments if s.id == segment_id), None)
        if segment is None:
            return False
        if segment is not self.current_segment:
            asked = {"learner_asked": True} if learner_asked else {}
            if self.current_segment:
                self.trace.record("segment_ended", segment=self.current_segment.id, **asked)
            self.current_segment = segment
            self._said = ""
            self._misses.pop(segment.id, None)
            self._missed_at_turn.pop(segment.id, None)
            self.trace.record("segment_started", segment=segment.id, **asked)
        return True

    def answer_missed(self, segment_id: str) -> dict:
        """The learner missed a segment's check question: what the tutor does next.

        The first miss gets the segment's first hint, the second its idea explained
        another way, and later ones the remaining hints, in order. A miss reported
        again before the learner has spoken again is refused, when the local voice
        detection hears the learner (without it, the session cannot tell).
        """
        segment = next((s for s in self.lesson.segments if s.id == segment_id), None)
        if segment is None:
            return {"ok": False, "error": f"no segment {segment_id!r} in this lesson"}
        if self.learner_turns and self._missed_at_turn.get(segment.id) == self.learner_turns:
            # Reported again before the learner answered again: Gemini sometimes repeats it.
            error = (
                "the learner has not answered again since the last missed answer; wait for "
                f"their answer, and call {tutor.ANSWER_MISSED} only if that answer misses"
            )
            self.trace.record("tool_refused", name=tutor.ANSWER_MISSED, error=error)
            return {"ok": False, "error": error}
        self._missed_at_turn[segment.id] = self.learner_turns
        misses = self._misses[segment.id] = self._misses.get(segment.id, 0) + 1
        self.trace.record("answer_missed", segment=segment.id, misses=misses)
        if misses == 2:
            self.trace.record("another_way", segment=segment.id)
            return tutor.another_way(segment)
        hint_index = 0 if misses == 1 else misses - 2
        if hint_index >= len(segment.hints):
            return tutor.no_more_hints()
        text = segment.hints[hint_index]
        self.trace.record("hint", segment=segment.id, text=text)
        return tutor.hint(text, segment.id)

    # The connection to the speech-to-speech service.

    def connection_closing(self, time_left: float | None) -> None:
        """The service has said it will close the connection in ``time_left`` seconds."""
        self.trace.record("connection_closing", time_left=time_left)

    def reconnecting(self, reason: str, resumption_handle: str | None) -> None:
        """The service is opening a new connection, resuming with ``resumption_handle``.

        The board lives on the server, so it carries on as it is.
        """
        self.trace.record("reconnection", reason=reason, resumption_handle=resumption_handle)

    def resume_note(self) -> str:
        """What the tutor is told when a reconnection cut it off mid-reply."""
        drawn = {op["shape"]["id"] for op in self.board.ops if op["op"] == "add-shape"}
        segment = self.current_segment
        shapes = [s for seg in self.lesson.segments for s in seg.shapes]
        on_board = ", ".join(f'"{s.id}"' for s in shapes if s.id in drawn)
        to_draw = [
            f'call {tutor.DRAW_SHAPE} with shape_id "{line.names}" just before you say: '
            f'"{line.say}"'
            for line in (segment.script if segment else ())
            if line.names and line.names not in drawn
        ]
        note = (
            "The connection dropped while you were speaking and is back now. Carry on "
            "with the segment from the sentence where you stopped; do not start it again."
        )
        if segment:
            note += f' You were giving segment "{segment.id}": {segment.idea}'
        if on_board:
            note += f" Already on the board, so do not draw them again: {on_board}."
        if to_draw:
            note += " Still to draw: " + "; ".join(to_draw) + "."
        else:
            note += " If you had already finished the segment, wait for the learner."
        return note

    def model_markup(self, markup: str) -> list[dict]:
        """The tutor wrote ``markup`` into its speech: record it, and apply a safe written call.

        Only calls that cannot apply twice are applied: drawing a shape not on the
        board yet, and going to a segment the tutor is not in. If the tutor also
        calls the tool for a shape drawn this way, that call draws nothing.
        Returns the board operations made.
        """
        ops: list[dict] = []
        recovered = []
        for name, arguments in written_calls(markup):
            if name == tutor.DRAW_SHAPE and not self.paused:
                shape = self.lesson.shape(str(arguments.get("shape_id")))
                if shape is None or shape.id in self.board.shapes:
                    continue
                self._drawn_from_markup.add(shape.id)
                ops += self.tutor_answers() + [self._traced(self.board.add_shape(shape))]
            elif name == tutor.GO_TO_SEGMENT and arguments.get("learner_asked") is not True:
                segment_id = str(arguments.get("segment_id"))
                current = self.current_segment.id if self.current_segment else None
                if segment_id == current or not self.go_to_segment(segment_id):
                    continue
            else:
                continue
            recovered.append({"name": name, "arguments": arguments})
        self.trace.record("model_markup", text=markup, recovered=recovered)
        return ops

    def apply_tool_call(self, call: FunctionCallFromLLM) -> list[dict]:
        """Apply a tutor tool call to the session; return the board operations it made."""
        arguments = dict(call.arguments)
        self.trace.record("tool_call", name=call.function_name, arguments=arguments)
        ops = self.tutor_answers()
        if call.function_name == tutor.GO_TO_SEGMENT:
            segment_id = str(arguments.get("segment_id"))
            learner_asked = arguments.get("learner_asked") is True
            if self.go_to_segment(segment_id, learner_asked=learner_asked):
                self._results[call.tool_call_id] = {"ok": True}
            else:
                error = f"no segment {segment_id!r} in this lesson"
                self._results[call.tool_call_id] = {"ok": False, "error": error}
            return ops
        if call.function_name == tutor.START_RECAP:
            self._end_segment()
            self.trace.record("recap_started")
            self._results[call.tool_call_id] = {"ok": True}
            return ops + [self._traced(self.board.fit_board())]
        if call.function_name == tutor.ASK_CHECK_QUESTION:
            segment_id = str(arguments.get("segment_id"))
            if any(s.id == segment_id for s in self.lesson.segments):
                self.trace.record("check_question", segment=segment_id)
                self._results[call.tool_call_id] = {"ok": True}
            else:
                error = f"no segment {segment_id!r} in this lesson"
                self._results[call.tool_call_id] = {"ok": False, "error": error}
            return ops
        if call.function_name in _PAUSE_TOOLS:
            self._results[call.tool_call_id] = {"ok": True}
            if call.function_name == tutor.PAUSE_LESSON:
                return ops + self.pause("voice")
            return ops + self.resume("voice")
        if call.function_name not in tutor.BOARD_TOOLS:
            return ops
        if call.function_name == tutor.DRAW_SHAPE and arguments.get("shape_id") in (
            self._drawn_from_markup
        ):
            # Already drawn when the tutor wrote this call out as text.
            self._drawn_from_markup.discard(arguments["shape_id"])
            self._results[call.tool_call_id] = {"ok": True}
            return ops
        if self.paused:
            error = f"the lesson is paused; call {tutor.RESUME_LESSON} first"
            self._results[call.tool_call_id] = {"ok": False, "error": error}
            self.trace.record("tool_refused", name=call.function_name, error=error)
            return ops
        try:
            op = self._board_op(call.function_name, arguments)
        except BoardError as error:
            self._results[call.tool_call_id] = {"ok": False, "error": str(error)}
            self.trace.record("tool_refused", name=call.function_name, error=str(error))
            return ops
        self._results[call.tool_call_id] = {"ok": True}
        if op is not None:
            ops.append(self._traced(op))
        return ops

    def pause(self, by: str) -> list[dict]:
        """Pause the lesson (``by`` voice or button): the board freezes, the tutor goes quiet.

        Paused by the button, the tutor is silenced at once. Paused by voice, the
        tutor's okay is heard, and it is silenced once that reply ends.
        """
        if self.paused:
            return []
        self.paused = True
        self.muted = by == "button"
        self.trace.record("paused", by=by)
        return [self._traced(self.board.freeze("pause"))]

    def resume(self, by: str) -> list[dict]:
        if not self.paused:
            return []
        self.paused = False
        self.muted = False
        self.trace.record("resumed", by=by)
        return [self._traced(self.board.unfreeze())] if self.board.frozen else []

    def learner_interrupted(self) -> list[dict]:
        """The tutor's reply was cut because the learner spoke: the board freezes."""
        if self.board.frozen is not None:
            return []
        return [self._traced(self.board.freeze("interruption"))]

    def tutor_said(self, words: str) -> None:
        """Words of the tutor's that went out to the learner's speaker."""
        self._said += words

    def next_line(self) -> str | None:
        """The current segment's first sentence the tutor has not said in full in this visit.

        The segment's sentences, then its check question; None when it has said them all.
        """
        segment = self.current_segment
        if segment is None:
            return None
        said = _letters(self._said)
        lines = [line.say for line in segment.script] + [segment.check_question]
        return next((line for line in lines if _letters(line) not in said), None)

    def question_context(self) -> tutor.QuestionContext:
        """What a question asked now is about: the segment, and the shape under the signal."""
        signal_on = self.board.signal_on
        last_drawn = next(reversed(self.board.shapes.values()), None)
        return tutor.QuestionContext(
            segment=self.current_segment,
            signal_on=self.board.shapes.get(signal_on) if signal_on else None,
            last_drawn=last_drawn,
            latest_annotation=self.latest_annotation,
            next_line=self.next_line(),
        )

    async def tell_tutor(self, note: str, *, run: bool = False, role: str = "developer") -> None:
        """Put a note in the tutor's context; with ``run``, the tutor answers it.

        Pipecat's realtime path takes the note into the speech-to-speech session at
        once, and asks the model to answer only after the tutor and the learner stop
        talking, so the note never cuts the tutor off. With nobody on the voice, the
        note waits in the context for the next voice connection.
        """
        message = {"role": role, "content": note}
        if self._voice is None:
            self.context.add_message(message)
            return
        await self._voice.queue_frames([LLMMessagesAppendFrame([message], run_llm=run)])

    def tutor_answers(self) -> list[dict]:
        """The tutor speaks or acts: once the learner has finished, the freeze ends."""
        if self.board.frozen != "interruption" or self.learner_speaking:
            return []
        return [self._traced(self.board.unfreeze())]

    def _traced(self, op: dict) -> dict:
        self.trace.record("board_op", op=op)
        return op

    def _board_op(self, name: str, arguments: dict) -> dict | None:
        board = self.board
        if name == tutor.DRAW_SHAPE:
            shape_id = str(arguments.get("shape_id"))
            shape = self.lesson.shape(shape_id)
            if shape is None:
                raise BoardError(f"no shape {shape_id!r} in this lesson")
            return board.add_shape(shape)
        if name == tutor.SIGNAL_SHAPE:
            return board.signal(
                str(arguments.get("shape_id")), str(arguments.get("mark", "circle"))
            )
        if name == tutor.CLEAR_SIGNAL:
            return board.clear_signal()
        if name == tutor.CROSS_OUT:
            return board.cross_out(str(arguments.get("shape_id")))
        if name == tutor.CONNECT_SHAPES:
            label = arguments.get("label")
            return board.connect(
                str(arguments.get("from_shape_id")),
                str(arguments.get("to_shape_id")),
                str(label) if label else None,
            )
        if name == tutor.MOVE_VIEW:
            return board.move_view(str(arguments.get("shape_id")))
        return None

    async def _tool_result(self, params: FunctionCallParams) -> None:
        # BoardRelay has already applied the call when it arrived; this handler
        # only tells the tutor how it went.
        result = self._results.pop(params.tool_call_id, {"ok": False, "error": "unknown call"})
        # WHEN_IDLE (run_llm=True): Gemini goes on speaking once the result is in.
        # SILENT (run_llm=False) left both 3.8 Live and 4 Live quiet after the
        # first draw call in the live test.
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=True))

    async def _answer_missed(self, params: FunctionCallParams) -> None:
        result = self.answer_missed(str(params.arguments.get("segment_id")))
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=True))


class BoardRelay(BaseLLMExtension):
    """Applies a tool call the moment it arrives from the speech-to-speech service.

    Pipecat runs tool handlers in their own task, which may start after the
    service has already pushed the words that follow the call. Sync is
    "drawn no later than the sentence that names it", so the board operation
    is sent here, inline, before the service pushes anything else.
    """

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session

    async def filter_function_calls(
        self, function_calls: Sequence[FunctionCallFromLLM]
    ) -> Sequence[FunctionCallFromLLM]:
        for call in function_calls:
            for op in self._session.apply_tool_call(call):
                await self.push_frame(RTVIServerMessageFrame(data=op))
        return function_calls


class ModelMarkup(FrameProcessor):
    """Takes the markup the model writes out of its speech, before anything reads it.

    Sits right after the speech-to-speech service, so the trace, the devices and the
    tutor's own context get the words without the markup. Each run of markup goes
    to :meth:`Session.model_markup`, which records it and may apply a written call.
    """

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._speech = MarkupFilter()
        self._text = MarkupFilter()  # the same words, as text frames for RTVI

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, TTSTextFrame):
                if not await self._filter(frame, self._speech.feed(frame.text), record=True):
                    return
            elif isinstance(frame, LLMTextFrame):
                if not await self._filter(frame, self._text.feed(frame.text), record=False):
                    return
            elif isinstance(frame, (TTSStoppedFrame, LLMFullResponseEndFrame, InterruptionFrame)):
                await self._flush()
        await self.push_frame(frame, direction)

    async def _filter(self, frame: TTSTextFrame | LLMTextFrame, out, *, record: bool) -> bool:
        """Put the filtered text in the frame; whether there is any text left to push."""
        if record:
            for markup in out.markup:
                for op in self._session.model_markup(markup):
                    await self.push_frame(RTVIServerMessageFrame(data=op))
        frame.text = out.text
        return bool(out.text)

    async def _flush(self) -> None:
        """The turn ended or was cut: let the held text go, as frames of its own."""
        for markup, frame_type, record in (
            (self._text, LLMTextFrame, False),
            (self._speech, TTSTextFrame, True),
        ):
            out = markup.flush()
            frame = (
                LLMTextFrame(out.text)
                if frame_type is LLMTextFrame
                else TTSTextFrame(out.text, text_type="sentence")
            )
            frame.includes_inter_frame_spaces = True
            if frame_type is LLMTextFrame:
                frame.append_to_context = False
            if await self._filter(frame, out, record=record):
                await self.push_frame(frame)


# The buttons a device presses, over the board WebSocket (or as RTVI client messages).
PAUSE = "pause"
RESUME = "resume"
BUTTONS = (PAUSE, RESUME)


@dataclass
class PauseInterruptionFrame(InterruptionFrame):
    """The pause button cuts the tutor off: an interruption the learner did not speak."""


class SpeechGate(FrameProcessor):
    """Stands between the speech-to-speech service and the voice device's speaker.

    It watches the tutor's speech on its way out: when the service cuts the
    tutor off because the learner spoke, the board freezes; when the tutor
    starts answering, once the learner has finished, it unfreezes. It takes the
    board's pause and resume buttons, and keeps the tutor silent while paused.

    It writes the words it lets out to the speaker into the trace, with the
    interruptions that cut them, as it passes them. A trace observer would take
    them a little later, from a queue, and under load behind what the gate
    writes as it happens: the board freezing after a sentence that ends later.
    """

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._sentences = TutorSentences(session.trace)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return
        session = self._session
        if isinstance(frame, PauseInterruptionFrame):
            pass
        elif isinstance(frame, InterruptionFrame):
            self._cut("learner")
            await self.push_frame(frame, direction)  # the voice stops first
            if session.paused:
                return
            await self._send(session.learner_interrupted())
            context = session.question_context()
            session.trace.record("question_context", **context.trace_fields())
            await session.tell_tutor(tutor.question_note(context, session.lesson.language))
            return
        elif isinstance(frame, RTVIClientMessageFrame):
            await self._button(frame.type)
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            session.learner_speaking = True
            session.learner_turns += 1
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            session.learner_speaking = False
        elif isinstance(frame, (TTSTextFrame, TTSAudioRawFrame)):
            if session.muted:
                return
            if isinstance(frame, TTSTextFrame):
                session.tutor_said(frame.text)
                self._sentences.add(frame.text, joined=frame.includes_inter_frame_spaces)
            await self._send(session.tutor_answers())
        elif isinstance(frame, (TTSStoppedFrame, LLMFullResponseEndFrame)):
            self._sentences.end()
            # A pause by voice silences the tutor once its okay is said.
            session.muted = session.paused
        await self.push_frame(frame, direction)

    def _cut(self, cause: str) -> None:
        """The tutor was cut off: write the sentence it was saying, then the interruption."""
        self._sentences.end()
        self._session.trace.record("interruption", cause=cause)

    async def _button(self, button: str) -> None:
        session = self._session
        if button == PAUSE:
            if ops := session.pause("button"):
                self._cut("pause")
                await self.broadcast_frame(PauseInterruptionFrame)
                await self._send(ops)
                await session.tell_tutor(tutor.PAUSED_NOTE)
        elif button == RESUME:
            if ops := session.resume("button"):
                await self._send(ops)
                await session.tell_tutor(tutor.RESUMED_NOTE, run=True)

    async def _send(self, ops: list[dict]) -> None:
        for op in ops:
            await self.push_frame(RTVIServerMessageFrame(data=op))
