"""The session server's core: one session of one lesson.

A session wires a speech-to-speech service to the tutor's tools, relays board
operations to the devices as RTVI server messages, and writes the trace. The same
:class:`Session` runs live (:mod:`tizzai.bot`, Gemini Live over SmallWebRTC) and
headless in tests (:mod:`tizzai.testing`, a scripted fake speech-to-speech service).
"""

from collections.abc import Sequence
from pathlib import Path

from pipecat.frames.frames import (
    FunctionCallFromLLM,
    FunctionCallResultProperties,
    LLMMessagesAppendFrame,
    LLMRunFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIServerMessageFrame
from pipecat.services.base_llm_extension import BaseLLMExtension
from pipecat.services.llm_service import FunctionCallParams, LLMService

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
from tizzai.quotes import quote_problems
from tizzai.trace import Trace, TraceObserver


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
        self.board = Board()
        self.current_segment: Segment | None = None  # none until the tutor enters the first
        self._misses: dict[str, int] = {}  # missed answers to each segment's check question
        self.trace.record("session_started", lesson=lesson.id, model=model)
        self.context = LLMContext()
        # What each tool call did, by tool call id, until its handler tells the tutor.
        self._results: dict[str, dict] = {}
        self._started = False
        # The pipeline of the current voice connection; none while nobody has the voice.
        self._voice: PipelineWorker | None = None
        # The learner's latest annotation, as the tutor was told it (for anchored answers).
        self.latest_annotation: str | None = None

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
    ) -> Pipeline:
        """The session pipeline around a speech-to-speech service."""
        s2s.add_extension(BoardRelay(self))
        for name in (
            *tutor.BOARD_TOOLS,
            tutor.GO_TO_SEGMENT,
            tutor.ASK_CHECK_QUESTION,
            tutor.START_RECAP,
        ):
            s2s.register_function(name, self._tool_result, cancel_on_interruption=False)
        s2s.register_function(
            tutor.ANSWER_MISSED, self._answer_missed, cancel_on_interruption=False
        )
        user, assistant = LLMContextAggregatorPair(self.context)
        processors = [transport_in, user, s2s, transport_out, assistant]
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
        await self._tell_tutor(f"{tutor.BOARD_NOTE} {seen.sentence}")
        return op

    async def erase(self, annotation_id: str, device: str | None = None) -> dict:
        """The learner erased one of their marks: it leaves the board; the trace records it."""
        op = self.board.erase(annotation_id)
        self.trace.record("board_op", op=op)
        self.trace.record("annotation_removed", device=device, id=annotation_id)
        return op

    async def _tell_tutor(self, text: str) -> None:
        """Give the tutor a note about the board, for it to answer once nobody is talking.

        Pipecat's realtime path takes the note into the speech-to-speech session at
        once, and asks the model to answer only after the tutor and the learner stop
        talking, so the note never cuts the tutor off. With nobody on the voice, the
        note waits in the context for the next voice connection.
        """
        message = {"role": "user", "content": text}
        if self._voice is None:
            self.context.add_message(message)
            return
        await self._voice.queue_frames([LLMMessagesAppendFrame([message], run_llm=True)])

    def voice_device_changed(self, device: str | None) -> None:
        self.trace.record("voice_device", device=device)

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
            self._misses.pop(segment.id, None)
            self.trace.record("segment_started", segment=segment.id, **asked)
        return True

    def answer_missed(self, segment_id: str) -> dict:
        """The learner missed a segment's check question: what the tutor does next.

        The first miss gets the segment's first hint, the second its idea explained
        another way, and later ones the remaining hints, in order.
        """
        segment = next((s for s in self.lesson.segments if s.id == segment_id), None)
        if segment is None:
            return {"ok": False, "error": f"no segment {segment_id!r} in this lesson"}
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
        return tutor.hint(text)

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

    def apply_tool_call(self, call: FunctionCallFromLLM) -> dict | None:
        """Apply a tutor tool call to the session; return the board operation, if any."""
        arguments = dict(call.arguments)
        self.trace.record("tool_call", name=call.function_name, arguments=arguments)
        if call.function_name == tutor.GO_TO_SEGMENT:
            segment_id = str(arguments.get("segment_id"))
            learner_asked = arguments.get("learner_asked") is True
            if self.go_to_segment(segment_id, learner_asked=learner_asked):
                self._results[call.tool_call_id] = {"ok": True}
            else:
                error = f"no segment {segment_id!r} in this lesson"
                self._results[call.tool_call_id] = {"ok": False, "error": error}
            return None
        if call.function_name == tutor.START_RECAP:
            self._end_segment()
            self.trace.record("recap_started")
            op = self.board.fit_board()
            self._results[call.tool_call_id] = {"ok": True}
            self.trace.record("board_op", op=op)
            return op
        if call.function_name == tutor.ASK_CHECK_QUESTION:
            segment_id = str(arguments.get("segment_id"))
            if any(s.id == segment_id for s in self.lesson.segments):
                self.trace.record("check_question", segment=segment_id)
                self._results[call.tool_call_id] = {"ok": True}
            else:
                error = f"no segment {segment_id!r} in this lesson"
                self._results[call.tool_call_id] = {"ok": False, "error": error}
            return None
        try:
            op = self._board_op(call.function_name, arguments)
        except BoardError as error:
            self._results[call.tool_call_id] = {"ok": False, "error": str(error)}
            self.trace.record("tool_refused", name=call.function_name, error=str(error))
            return None
        self._results[call.tool_call_id] = {"ok": True}
        if op is not None:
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
            if op := self._session.apply_tool_call(call):
                await self.push_frame(RTVIServerMessageFrame(data=op))
        return function_calls
