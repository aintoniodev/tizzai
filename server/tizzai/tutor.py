"""What the tutor is told and what it can do: its instructions and its tools.

The instructions are built from the lesson for each session. The lesson is given
as explicit numbered steps ("call draw_shape with shape_id ...", "say: ..."): the
walking skeleton found that Gemini 4 Live draws reliably, and before the sentence
that names the shape, when the steps are spelled out this way.

The tools are non-blocking: the tutor keeps talking while the server acts on them.
"""

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema

from tizzai.lesson import Lesson

DRAW_SHAPE = "draw_shape"
GO_TO_SEGMENT = "go_to_segment"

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
- Call {GO_TO_SEGMENT} as each segment begins.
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
    return ToolsSchema(standard_tools=[draw, go_to_segment])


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
