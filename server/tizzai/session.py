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
from tizzai.lesson import Lesson, Segment
from tizzai.trace import Trace, TraceObserver


class Session:
    def __init__(self, lesson: Lesson, *, trace_dir: Path, model: str) -> None:
        self.lesson = lesson
        self.board = Board()
        self.trace = Trace.create(trace_dir, lesson.id)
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

    # The connection to the speech-to-speech service.

    def connection_closing(self, time_left: float | None) -> None:
        """The service has said it will close the connection in ``time_left`` seconds."""
        self.trace.record("connection_closing", time_left=time_left)

    def reconnecting(self, reason: str, resumption_handle: str | None) -> None:
        """The service is opening a new connection, resuming with ``resumption_handle``.

        The board lives on the server, so it carries on as it is.
        """
        self.trace.record("reconnection", reason=reason, resumption_handle=resumption_handle)

    @property
    def current_segment(self) -> Segment:
        """The segment the tutor is giving.

        The walking skeleton gives the first segment only; the session state of
        ticket #4 replaces this.
        """
        return self.lesson.segments[0]

    def resume_note(self) -> str:
        """What the tutor is told when a reconnection cut it off mid-reply."""
        drawn = {op["shape"]["id"] for op in self.board.ops if op["op"] == "add-shape"}
        segment = self.current_segment
        on_board = ", ".join(f'"{s.id}"' for s in segment.shapes if s.id in drawn)
        to_draw = [
            f'call {tutor.DRAW_SHAPE} with shape_id "{line.names}" just before you say: '
            f'"{line.say}"'
            for line in segment.script
            if line.names and line.names not in drawn
        ]
        note = (
            "The connection dropped while you were speaking and is back now. Carry on "
            "with the segment from the sentence where you stopped; do not start it again."
        )
        if on_board:
            note += f" Already on the board, so do not draw them again: {on_board}."
        if to_draw:
            note += " Still to draw: " + "; ".join(to_draw) + "."
        else:
            note += " If you had already finished the segment, wait for the learner."
        return note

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
