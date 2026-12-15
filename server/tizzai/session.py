"""The session server's core: one session of one lesson.

A session wires a speech-to-speech service to the tutor's tools, relays board
operations to the devices as RTVI server messages, and writes the trace. The same
:class:`Session` runs live (:mod:`tizzai.bot`, Gemini Live over SmallWebRTC) and
headless in tests (:mod:`tizzai.testing`, a scripted fake speech-to-speech service).
"""

from collections.abc import Sequence
from pathlib import Path

from pipecat.audio.vad.vad_analyzer import VADAnalyzer
from pipecat.frames.frames import FunctionCallFromLLM, FunctionCallResultProperties, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIServerMessageFrame
from pipecat.services.base_llm_extension import BaseLLMExtension
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies

from tizzai import tutor
from tizzai.board import Board, BoardError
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
        self.trace.record("session_started", lesson=lesson.id, model=model)
        self.context = LLMContext()
        # What each tool call did, by tool call id, until its handler tells the tutor.
        self._results: dict[str, dict] = {}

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
        for name in (*tutor.BOARD_TOOLS, tutor.GO_TO_SEGMENT):
            s2s.register_function(name, self._tool_result, cancel_on_interruption=False)
        user, assistant = LLMContextAggregatorPair(
            self.context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=vad,
                user_turn_strategies=ExternalUserTurnStrategies(enable_interruptions=False),
            ),
        )
        processors = [transport_in, user, s2s, transport_out, assistant]
        return Pipeline([p for p in processors if p is not None])

    async def start(self, worker: PipelineWorker) -> None:
        """Start giving the lesson: the device is ready to hear the tutor and show the board."""
        self.context.add_message(
            {"role": "developer", "content": "The learner is ready. Start the lesson now."}
        )
        await worker.queue_frames([LLMRunFrame()])

    def end(self) -> None:
        if self.current_segment:
            self.trace.record("segment_ended", segment=self.current_segment.id)
            self.current_segment = None
        self.trace.record("session_ended")
        self.trace.close()

    def go_to_segment(self, segment_id: str) -> bool:
        """Move the session to a segment: the current one ends and this one starts."""
        segment = next((s for s in self.lesson.segments if s.id == segment_id), None)
        if segment is None:
            return False
        if segment is not self.current_segment:
            if self.current_segment:
                self.trace.record("segment_ended", segment=self.current_segment.id)
            self.current_segment = segment
            self.trace.record("segment_started", segment=segment.id)
        return True

    def apply_tool_call(self, call: FunctionCallFromLLM) -> dict | None:
        """Apply a tutor tool call to the session; return the board operation, if any."""
        arguments = dict(call.arguments)
        self.trace.record("tool_call", name=call.function_name, arguments=arguments)
        if call.function_name == tutor.GO_TO_SEGMENT:
            segment_id = str(arguments.get("segment_id"))
            if self.go_to_segment(segment_id):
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
