"""The session server's core: one session of one lesson.

A session wires a speech-to-speech service to the tutor's tools, relays board
operations to the devices as RTVI server messages, and writes the trace. The same
:class:`Session` runs live (:mod:`tizzai.bot`, Gemini Live over SmallWebRTC) and
headless in tests (:mod:`tizzai.testing`, a scripted fake speech-to-speech service).
"""

from collections.abc import Sequence
from pathlib import Path

from pipecat.frames.frames import FunctionCallFromLLM, FunctionCallResultProperties, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIServerMessageFrame
from pipecat.services.base_llm_extension import BaseLLMExtension
from pipecat.services.llm_service import FunctionCallParams, LLMService

from tizzai import tutor
from tizzai.board import Board
from tizzai.lesson import Lesson, LessonError, Segment, lesson_id, load_lesson
from tizzai.trace import Trace, TraceObserver


class SessionRefused(Exception):
    """The session did not start: its lesson is broken. The trace says why."""

    def __init__(self, error: LessonError, trace_path: Path) -> None:
        super().__init__(str(error))
        self.problems = error.problems
        self.trace_path = trace_path


class Session:
    def __init__(self, lesson: Lesson | Path, *, trace_dir: Path, model: str) -> None:
        """A session of a lesson, given as its file or as a lesson already loaded.

        A broken lesson file is refused before the session starts: the trace
        records ``session_refused`` with the checker's problems, and
        :class:`SessionRefused` is raised.
        """
        if isinstance(lesson, Lesson):
            self.trace = Trace.create(trace_dir, lesson.id)
        else:
            self.trace = Trace.create(trace_dir, lesson_id(lesson))
            try:
                lesson = load_lesson(lesson)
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
        s2s.register_function(tutor.DRAW_SHAPE, self._draw_shape, cancel_on_interruption=False)
        for name in (tutor.GO_TO_SEGMENT, tutor.ASK_CHECK_QUESTION):
            s2s.register_function(name, self._segment_tool, cancel_on_interruption=False)
        s2s.register_function(tutor.START_RECAP, self._start_recap, cancel_on_interruption=False)
        s2s.register_function(
            tutor.ANSWER_MISSED, self._answer_missed, cancel_on_interruption=False
        )
        user, assistant = LLMContextAggregatorPair(self.context)
        processors = [transport_in, user, s2s, transport_out, assistant]
        return Pipeline([p for p in processors if p is not None])

    async def start(self, worker: PipelineWorker) -> None:
        """Start giving the lesson: the device is ready to hear the tutor and show the board."""
        self.context.add_message(
            {"role": "developer", "content": "The learner is ready. Start the lesson now."}
        )
        await worker.queue_frames([LLMRunFrame()])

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

    def apply_tool_call(self, call: FunctionCallFromLLM) -> dict | None:
        """Apply a tutor tool call to the session; return the board operation, if any."""
        arguments = dict(call.arguments)
        self.trace.record("tool_call", name=call.function_name, arguments=arguments)
        if call.function_name == tutor.GO_TO_SEGMENT:
            self.go_to_segment(
                str(arguments.get("segment_id")),
                learner_asked=arguments.get("learner_asked") is True,
            )
            return None
        if call.function_name == tutor.START_RECAP:
            self._end_segment()
            self.trace.record("recap_started")
            op = self.board.fit_board()
            self.trace.record("board_op", op=op)
            return op
        if call.function_name == tutor.ASK_CHECK_QUESTION:
            self.trace.record("check_question", segment=arguments.get("segment_id"))
            return None
        if call.function_name != tutor.DRAW_SHAPE:
            return None
        shape = self.lesson.shape(str(arguments.get("shape_id")))
        if shape is None:
            return None
        op = self.board.add_shape(shape)
        self.trace.record("board_op", op=op)
        return op

    async def _draw_shape(self, params: FunctionCallParams) -> None:
        # BoardRelay has already drawn the shape when the call arrived; this
        # handler only tells the tutor how it went.
        shape_id = params.arguments.get("shape_id")
        if self.lesson.shape(str(shape_id)) is None:
            result = {"ok": False, "error": f"no shape {shape_id!r} in this lesson"}
        else:
            result = {"ok": True}
        # WHEN_IDLE (run_llm=True): Gemini goes on speaking once the result is in.
        # SILENT (run_llm=False) left both 3.8 Live and 4 Live quiet after the
        # first draw call in the live test.
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=True))

    async def _segment_tool(self, params: FunctionCallParams) -> None:
        # BoardRelay has already applied the call to the session when it arrived.
        segment_id = params.arguments.get("segment_id")
        if any(s.id == segment_id for s in self.lesson.segments):
            result = {"ok": True}
        else:
            result = {"ok": False, "error": f"no segment {segment_id!r} in this lesson"}
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=True))

    async def _start_recap(self, params: FunctionCallParams) -> None:
        # BoardRelay has already shown the whole board when the call arrived.
        await params.result_callback(
            {"ok": True}, properties=FunctionCallResultProperties(run_llm=True)
        )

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
