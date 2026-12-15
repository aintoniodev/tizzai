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
from tizzai.lesson import Lesson, LessonError, lesson_id, load_lesson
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
        self.trace.record("session_ended")
        self.trace.close()

    def apply_tool_call(self, call: FunctionCallFromLLM) -> dict | None:
        """Apply a tutor tool call to the board; return the board operation, if any."""
        arguments = dict(call.arguments)
        self.trace.record("tool_call", name=call.function_name, arguments=arguments)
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


class BoardRelay(BaseLLMExtension):
    """Draws on the board the moment a tool call arrives from the speech-to-speech service.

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
