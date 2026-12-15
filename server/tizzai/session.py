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
from tizzai.board import Board, BoardError
from tizzai.lesson import Lesson
from tizzai.trace import Trace, TraceObserver


class Session:
    def __init__(self, lesson: Lesson, *, trace_dir: Path, model: str) -> None:
        self.lesson = lesson
        self.board = Board()
        self.trace = Trace.create(trace_dir, lesson.id)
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
    ) -> Pipeline:
        """The session pipeline around a speech-to-speech service."""
        s2s.add_extension(BoardRelay(self))
        for name in tutor.BOARD_TOOLS:
            s2s.register_function(name, self._board_tool, cancel_on_interruption=False)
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
            return board.signal(str(arguments.get("shape_id")), str(arguments.get("mark", "circle")))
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

    async def _board_tool(self, params: FunctionCallParams) -> None:
        # BoardRelay has already applied the call when it arrived; this handler
        # only tells the tutor how it went.
        result = self._results.pop(params.tool_call_id, {"ok": False, "error": "unknown call"})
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
