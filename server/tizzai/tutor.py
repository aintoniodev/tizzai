"""What the tutor is told and what it can do: its instructions and its tools.

The instructions are built from the lesson for each session. The lesson is given
as explicit numbered steps ("call draw_shape with shape_id ...", "say: ..."): the
walking skeleton found that Gemini 4 Live draws reliably, and before the sentence
that names the shape, when the steps are spelled out this way.

The tools are non-blocking: the tutor keeps talking while the server acts on them.
"""

from dataclasses import dataclass

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema

from tizzai.board import SIGNAL_MARKS
from tizzai.lesson import Lesson, Segment, Shape

DRAW_SHAPE = "draw_shape"
GO_TO_SEGMENT = "go_to_segment"
SIGNAL_SHAPE = "signal_shape"
CLEAR_SIGNAL = "clear_signal"
CROSS_OUT = "cross_out_shape"
CONNECT_SHAPES = "connect_shapes"
MOVE_VIEW = "move_view"
PAUSE_LESSON = "pause_lesson"
RESUME_LESSON = "resume_lesson"

# Every tool that changes the board.
BOARD_TOOLS = (DRAW_SHAPE, SIGNAL_SHAPE, CLEAR_SIGNAL, CROSS_OUT, CONNECT_SHAPES, MOVE_VIEW)

_LANGUAGE_NAMES = {"es": "Spanish (Spain)", "en": "English"}
_DONT_KNOW = {"es": "no lo sé", "en": "I don't know"}


def instructions(lesson: Lesson) -> str:
    """The tutor's system instruction, built from the lesson for one session."""
    language = _LANGUAGE_NAMES[lesson.language]
    steps = _Steps()
    steps.add(f'say: "{lesson.thread}"')
    for number, segment in enumerate(lesson.segments, start=1):
        steps.heading(f"Segment {number} of {len(lesson.segments)}. Its one idea: {segment.idea}")
        steps.add(f'call {GO_TO_SEGMENT} with segment_id "{segment.id}"')
        for line in segment.script:
            if line.names:
                steps.add(f'call {DRAW_SHAPE} with shape_id "{line.names}"')
            steps.add(f'say: "{line.say}"')
        steps.add(f'ask: "{segment.check_question}"')
        steps.note("Then stop and wait for the learner's answer.")
        hints = " / ".join(f'"{hint}"' for hint in segment.hints)
        steps.note(f"If the answer misses the idea, give these hints, in order: {hints}")

    shapes = "\n".join(
        f'- "{s.id}": {s.kind} labelled "{s.label}"' for seg in lesson.segments for s in seg.shapes
    )
    return f"""You are a tutor at a shared whiteboard, giving a prepared lesson out loud.

Rules:
- Speak natural {language}. Talk to the learner as "tú".
- Use short sentences.
- Every shape is drawn by calling {DRAW_SHAPE} immediately before the sentence that
  names it, never after it, and never skipped. The call does not interrupt you:
  keep talking right after it.
- When a sentence talks again about a shape already on the board, call
  {SIGNAL_SHAPE} on that shape just before it, and {CLEAR_SIGNAL} once you move on.
- To link two shapes, call {CONNECT_SHAPES} just before the sentence that links them.
  When an idea is rejected, call {CROSS_OUT} on its shape just before saying so.
  To go back to a shape out of view, call {MOVE_VIEW}.
- Call {GO_TO_SEGMENT} as each segment begins.
- The learner can interrupt you at any moment by speaking. Stop, and answer their
  question briefly, drawing over the part of the board it is about: signal that
  shape, or connect or draw next to it. Then go on with the segment from the
  sentence you were saying; do not start it over.
- If the question is outside the lesson, answer it in one or two short sentences,
  say that you go back to the lesson, and go back to it.
- If the learner asks to pause, call {PAUSE_LESSON}, say a short okay, and say
  nothing more until they ask to go on. Then call {RESUME_LESSON} and go on from
  the sentence you were saying.
- Ask each check question once, as written, then wait for the learner.
- When the learner misses a check question, give a hint. Never give the answer.
- Say only what the lesson says. If you do not know something, say "{_DONT_KNOW[lesson.language]}".

Lesson: {lesson.title}
Narrative thread: {lesson.thread}

Shapes you can draw:
{shapes}

Give the lesson doing every step in this order. Open with the narrative thread's
sentence, the first step, and go straight on to step 2. Do every step up to the
next "ask" step in one go, without stopping and without waiting for the learner.
Only after an "ask" step, stop and wait for the learner; once they have answered,
carry on with the next step in the same way.
{steps}

When the learner is ready, start with step 1.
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
    go_to_segment = FunctionSchema(
        name=GO_TO_SEGMENT,
        description=(
            "Mark that the lesson moves to a segment. Call it as the segment begins. "
            "It returns at once; keep talking."
        ),
        properties={
            "segment_id": {
                "type": "string",
                "enum": [segment.id for segment in lesson.segments],
                "description": "The id of the segment that begins.",
            }
        },
        required=["segment_id"],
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
    pause = FunctionSchema(
        name=PAUSE_LESSON,
        description=(
            "Pause the lesson because the learner asked to: the board freezes and you "
            "stay silent until they ask to go on. It returns at once."
        ),
        properties={},
        required=[],
    )
    resume = FunctionSchema(
        name=RESUME_LESSON,
        description=(
            "Resume the paused lesson because the learner asked to go on. It returns at "
            "once; go on from the sentence you were saying."
        ),
        properties={},
        required=[],
    )
    return ToolsSchema(
        standard_tools=[
            draw,
            signal,
            clear,
            cross_out,
            connect,
            move_view,
            go_to_segment,
            pause,
            resume,
        ]
    )


def _shape_id(shape_ids: list[str], description: str) -> dict:
    return {"type": "string", "enum": shape_ids, "description": description}


class _Steps:
    """Numbered steps, with unnumbered headings and notes between them."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._count = 0

    def add(self, step: str) -> None:
        self._count += 1
        self._lines.append(f"{self._count}. {step}")

    def heading(self, text: str) -> None:
        self._lines.append(f"\n{text}")

    def note(self, text: str) -> None:
        self._lines.append(f"   {text}")

    def __str__(self) -> str:
        return "\n".join(self._lines)


@dataclass(frozen=True)
class QuestionContext:
    """What the learner's question is about, as the session stands when they interrupt.

    It reaches the tutor with the question, so the answer can draw over that part
    of the board. Add a field here, to :meth:`trace_fields` and to
    :func:`question_note` to give the tutor more (such as the learner's latest
    annotation).
    """

    segment: Segment | None
    signal_on: Shape | None  # the shape under the signal
    last_drawn: Shape | None  # the shape drawn last, for when nothing is signalled

    def trace_fields(self) -> dict:
        return {
            "segment": self.segment.id if self.segment else None,
            "signal_on": self.signal_on.id if self.signal_on else None,
            "last_drawn": self.last_drawn.id if self.last_drawn else None,
        }


def question_note(context: QuestionContext) -> str:
    """What the session tells the tutor when the learner interrupts it."""
    lines = ["The learner has just interrupted you to ask something."]
    if context.segment:
        lines.append(
            f'You are in segment "{context.segment.id}". Its one idea: {context.segment.idea}'
        )
    if context.signal_on:
        shape = context.signal_on
        lines.append(
            f'The signal is on shape "{shape.id}", labelled "{shape.label}": the question is '
            "most likely about it. Answer by drawing over it."
        )
    elif context.last_drawn:
        shape = context.last_drawn
        lines.append(
            f'Nothing is signalled. The shape you drew last is "{shape.id}", labelled '
            f'"{shape.label}".'
        )
    lines.append(
        "Answer briefly. If the question is outside the lesson, answer it in one or two "
        "short sentences and say you go back to the lesson."
    )
    if context.segment:
        lines.append(
            f'Then go on with segment "{context.segment.id}" from the sentence you were '
            "saying. Do not start it over and do not move to another segment."
        )
    return "\n".join(lines)


PAUSED_NOTE = (
    "The learner pressed the pause button. Say nothing until the lesson resumes. "
    f"If they ask to go on, call {RESUME_LESSON}."
)
RESUMED_NOTE = (
    "The learner pressed the resume button. Go on with the lesson from the sentence "
    "you were saying when it paused."
)
