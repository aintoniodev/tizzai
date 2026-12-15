"""What the tutor is told and what it can do: its instructions and its tools.

The tools are non-blocking: the tutor keeps talking while the server draws.
"""

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema

from tizzai.lesson import Lesson

DRAW_SHAPE = "draw_shape"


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
    return ToolsSchema(standard_tools=[draw])


def _language_name(code: str) -> str:
    return {"es": "Spanish (Spain)", "en": "English"}.get(code, code)
