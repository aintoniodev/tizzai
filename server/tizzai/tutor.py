"""What the tutor is told and what it can do: its instructions and its tools.

The tools are non-blocking: the tutor keeps talking while the server draws.
"""

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema

from tizzai.board import SIGNAL_MARKS
from tizzai.lesson import Lesson

DRAW_SHAPE = "draw_shape"
SIGNAL_SHAPE = "signal_shape"
CLEAR_SIGNAL = "clear_signal"
CROSS_OUT = "cross_out_shape"
CONNECT_SHAPES = "connect_shapes"
MOVE_VIEW = "move_view"

# Every tool that changes the board.
BOARD_TOOLS = (DRAW_SHAPE, SIGNAL_SHAPE, CLEAR_SIGNAL, CROSS_OUT, CONNECT_SHAPES, MOVE_VIEW)


def instructions(lesson: Lesson) -> str:
    """The tutor's system instruction, built from the lesson for one session."""
    segment = lesson.segments[0]
    shapes = "\n".join(f'- "{s.id}": {s.kind} labelled "{s.label}"' for s in segment.shapes)
    steps = []
    for line in segment.script:
        if line.names:
            steps.append(f'call {DRAW_SHAPE} with shape_id "{line.names}"')
        steps.append(f'say: "{line.say}"')
    script = "\n".join(f"{i}. {step}" for i, step in enumerate(steps, start=1))
    return f"""You are a tutor at a shared whiteboard, giving a prepared lesson out loud.

Rules:
- Speak natural {_language_name(lesson.language)}. Talk to the learner as "tú".
- Use short sentences.
- Every shape is drawn by calling {DRAW_SHAPE} immediately before the sentence that
  names it, never after it, and never skipped. The call does not interrupt you:
  keep talking right after it.
- When a sentence talks again about a shape already on the board, call
  {SIGNAL_SHAPE} on that shape just before it, and {CLEAR_SIGNAL} once you move on.
- To link two shapes, call {CONNECT_SHAPES} just before the sentence that links them.
  When an idea is rejected, call {CROSS_OUT} on its shape just before saying so.
  To go back to a shape out of view, call {MOVE_VIEW}.
- Say only what the lesson says. If you do not know something, say "no lo sé".

Lesson: {lesson.title}
Narrative thread: {lesson.thread}

Current segment: {segment.idea}
Shapes you can draw:
{shapes}

Give the whole segment in one go, doing every step in this order, without stopping
to wait for the learner:
{script}

When the learner is ready, start with the first sentence and carry on to the last.
"""


def tools(lesson: Lesson) -> ToolsSchema:
    shape_ids = [s.id for segment in lesson.segments for s in segment.shapes]
    draw = FunctionSchema(
        name=DRAW_SHAPE,
        description=(
            "Draw one of the lesson's shapes on the board. Call it just before the "
            "sentence that names the shape. It returns at once; keep talking."
        ),
        properties={
            "shape_id": {
                "type": "string",
                "enum": shape_ids,
                "description": "The id of the shape to draw.",
            }
        },
        required=["shape_id"],
    )
    signal = FunctionSchema(
        name=SIGNAL_SHAPE,
        description=(
            "Put a signal on a shape already on the board, so the learner knows where to "
            "look: a circle around it, an underline or the pointer. Call it just before a "
            "sentence that talks about that shape again. The signal stays until you clear "
            "it or signal another shape. It returns at once; keep talking."
        ),
        properties={
            "shape_id": _shape_id(shape_ids, "The id of a shape already on the board."),
            "mark": {
                "type": "string",
                "enum": list(SIGNAL_MARKS),
                "description": "How to mark it; circle unless another mark reads better.",
            },
        },
        required=["shape_id"],
    )
    clear = FunctionSchema(
        name=CLEAR_SIGNAL,
        description=(
            "Take the signal off the board once the talk moves on from the shape it marks. "
            "It returns at once; keep talking."
        ),
        properties={},
        required=[],
    )
    cross_out = FunctionSchema(
        name=CROSS_OUT,
        description=(
            "Cross out a shape on the board when its idea is rejected. The shape stays, "
            "crossed out. Call it just before the sentence that rejects the idea. "
            "It returns at once; keep talking."
        ),
        properties={"shape_id": _shape_id(shape_ids, "The id of a shape on the board.")},
        required=["shape_id"],
    )
    connect = FunctionSchema(
        name=CONNECT_SHAPES,
        description=(
            "Draw an arrow from one shape on the board to another, with an optional short "
            "label written on the arrow. Call it just before the sentence that links them. "
            "It returns at once; keep talking."
        ),
        properties={
            "from_shape_id": _shape_id(shape_ids, "Where the arrow starts."),
            "to_shape_id": _shape_id(shape_ids, "Where the arrow points."),
            "label": {"type": "string", "description": "A few words on the arrow, or none."},
        },
        required=["from_shape_id", "to_shape_id"],
    )
    move_view = FunctionSchema(
        name=MOVE_VIEW,
        description=(
            "Bring a shape on the board into view on every device, for example to go back "
            "to an earlier part of the drawing. It returns at once; keep talking."
        ),
        properties={"shape_id": _shape_id(shape_ids, "The id of a shape on the board.")},
        required=["shape_id"],
    )
    return ToolsSchema(standard_tools=[draw, signal, clear, cross_out, connect, move_view])


def _shape_id(shape_ids: list[str], description: str) -> dict:
    return {"type": "string", "enum": shape_ids, "description": description}


def _language_name(code: str) -> str:
    return {"es": "Spanish (Spain)", "en": "English"}.get(code, code)
