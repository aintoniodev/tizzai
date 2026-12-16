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
ASK_CHECK_QUESTION = "ask_check_question"
ANSWER_MISSED = "answer_missed"
START_RECAP = "start_recap"

# How a note about the learner's marks on the board starts, when the session tells the tutor.
BOARD_NOTE = "On the board:"


def board_note(seen: str) -> str:
    """The note that tells the tutor about a learner's mark, ``seen`` as the board describes it.

    The tutor reads it once it stops talking, often right after it asks a check
    question, and Gemini Live takes it as a user turn: the note says that the
    learner has not spoken, so the tutor does not judge the mark as their answer.
    """
    return (
        f"{BOARD_NOTE} {seen} The learner has not said anything: this is a mark they "
        "drew, not an answer to your question. Name what they marked, by its label."
    )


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
        steps.add(f'call {ASK_CHECK_QUESTION} with segment_id "{segment.id}"')
        steps.add(f'ask: "{segment.check_question}"')
        steps.note("Then stop and wait for the learner's answer.")
        steps.note(
            f'If the answer misses the idea, call {ANSWER_MISSED} with segment_id "{segment.id}" '
            "and do what it returns."
        )
    steps.heading("Recap: the whole board, and how the ideas tie together.")
    steps.add(f"call {START_RECAP}")
    for segment in lesson.segments:
        steps.add(f'say: "{segment.idea}"')
    steps.add(f'say: "{lesson.thread}"')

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
- You act on the board only by calling tools. Never write a tool call, its name,
  a tag or anything in angle brackets into what you say: every word you say is
  spoken to the learner.
- When a sentence talks again about a shape already on the board, call
  {SIGNAL_SHAPE} on that shape just before it, and {CLEAR_SIGNAL} once you move on.
- To link two shapes, call {CONNECT_SHAPES} just before the sentence that links them.
  When an idea is rejected, call {CROSS_OUT} on its shape just before saying so.
  To go back to a shape out of view, call {MOVE_VIEW}.
- A message starting with "{BOARD_NOTE}" tells you what the learner just drew on the
  board. Say in one short sentence what they marked, by the shape's label, then go
  on from where you were. If it asks something, answer it first.
- Call {GO_TO_SEGMENT} as each segment begins.
- If the learner asks to skip a segment, or to go back to an earlier one, call
  {GO_TO_SEGMENT} with the segment to go to and learner_asked true, then give that
  segment from its first step on, as written.
- The learner can interrupt you at any moment by speaking. Stop, and answer their
  question briefly, drawing over the part of the board it is about: signal that
  shape, or connect or draw next to it. Then go on with the segment from the
  sentence you were saying; do not start it over. If they ask to skip the segment
  or go back to an earlier one, do that instead, as above.
- If the learner asks to pause, call {PAUSE_LESSON}, say a short okay, and say
  nothing more until they ask to go on. Then call {RESUME_LESSON} and go on from
  the sentence you were saying.
- Ask each check question once, as written, then wait for the learner.
- You judge each answer to a check question, and only that. While a check question
  waits, a guess the learner phrases as a question is still their answer. If it
  hits the idea, say so in a few words and go on. If it misses the idea, call
  {ANSWER_MISSED} first, before you say anything, and do exactly what it returns: a
  hint, or another way to explain the idea. Do this every time an answer misses,
  also after a hint. Never correct the answer yourself and never give the answer.
- Teach only the lesson's claims: what its steps below say, and the other way to
  explain an idea that {ANSWER_MISSED} gives you. Add no fact, number, name or
  example of your own to them, even one you believe true.
- When the learner asks something outside the lesson, give a short answer, then
  go back to the narrative thread where you left it. Only when you are not sure of
  the answer, say "{_DONT_KNOW[lesson.language]}" rather than invent one.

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
    def segment_id(description: str) -> dict:
        return {
            "type": "string",
            "enum": [segment.id for segment in lesson.segments],
            "description": description,
        }

    shape_ids = [
        s.id for segment in lesson.segments for s in segment.shapes + segment.another_way.shapes
    ]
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
            "Mark that the lesson moves to a segment. Call it as the segment begins, "
            "and when the learner asks to skip a segment or go back to an earlier one. "
            "It returns at once; keep talking."
        ),
        properties={
            "segment_id": segment_id("The id of the segment that begins."),
            "learner_asked": {
                "type": "boolean",
                "description": (
                    "True when the learner asked to skip a segment or go back to an earlier one."
                ),
            },
        },
        required=["segment_id"],
    )
    ask = FunctionSchema(
        name=ASK_CHECK_QUESTION,
        description=(
            "Mark that you are about to ask a segment's check question. Call it just "
            "before you ask it. It returns at once; ask the question right away."
        ),
        properties={"segment_id": segment_id("The id of the segment whose question you ask.")},
        required=["segment_id"],
    )
    missed = FunctionSchema(
        name=ANSWER_MISSED,
        description=(
            "Call it every time the learner's answer to a check question misses the idea, "
            "before you say anything about the answer: also after a hint, and also when "
            "the answer is a guess, comes as a question, or is not knowing. It returns "
            "what to do next: a hint to say, or steps that explain the idea another way. "
            "Do them, then wait for the learner to try again. Never correct the answer "
            "or give a hint of your own instead."
        ),
        properties={"segment_id": segment_id("The id of the segment whose question was missed.")},
        required=["segment_id"],
    )
    recap = FunctionSchema(
        name=START_RECAP,
        description=(
            "Start the recap at the end of the lesson: the board zooms out to show "
            "everything drawn. It returns at once; keep talking."
        ),
        properties={},
        required=[],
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
            ask,
            missed,
            recap,
            pause,
            resume,
        ]
    )


def _shape_id(shape_ids: list[str], description: str) -> dict:
    return {"type": "string", "enum": shape_ids, "description": description}


def _judge_the_answer(segment_id: str) -> str:
    """How to judge the learner's next answer to a check question.

    Gemini Live often judged a second wrong answer itself ("casi, pero no") instead
    of calling the tool, so the hint and the other way never came from the server.
    The result of the tool for a missed answer is the latest thing the tutor reads
    before the learner answers again. (The result of asking the check question is not
    the place: Gemini answers a result once its turn ends, and asked the question twice.)
    """
    return (
        "A guess phrased as a question is still an answer. If the answer misses the "
        f"idea (a wrong idea, a guess, or not knowing), first call {ANSWER_MISSED} with "
        f'segment_id "{segment_id}", before you say anything, and do what it returns. Do '
        "not correct the answer or give a hint of your own."
    )


def hint(text: str, segment_id: str) -> dict:
    """What the tutor is told to do after a missed answer, with a hint to give."""
    steps = _Steps()
    steps.add(f'say: "{text}"')
    return {
        "next": (
            "The answer misses the idea. Say this hint, and nothing else. Do not give "
            "the answer and do not ask the check question again. Then stop and wait "
            "for the learner to try again. If that answer misses too, do not repeat "
            f"this hint and do not explain it yourself: call {ANSWER_MISSED} again, and "
            "it gives you another way to explain the idea, with a new drawing. "
            + _judge_the_answer(segment_id)
        ),
        "steps": str(steps),
    }


def another_way(segment: Segment) -> dict:
    """What the tutor is told after a second missed answer: explain the idea another way."""
    steps = _Steps()
    for line in segment.another_way.script:
        if line.names:
            steps.add(f'call {DRAW_SHAPE} with shape_id "{line.names}"')
        steps.add(f'say: "{line.say}"')
    return {
        "next": (
            "The learner missed again. Explain the idea another way: do these steps in "
            "one go, drawing each shape just before the sentence that names it. Then "
            "invite the learner to explain the idea once more, without asking the check "
            "question again, and wait. " + _judge_the_answer(segment.id)
        ),
        "steps": str(steps),
    }


def no_more_hints() -> dict:
    return {
        "next": (
            "There are no hints left. Do not give the answer. Tell the learner, in one "
            "short sentence, that you will come back to it, and carry on with the next step."
        )
    }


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
    :func:`question_note` to give the tutor more.
    """

    segment: Segment | None
    signal_on: Shape | None  # the shape under the signal
    last_drawn: Shape | None  # the shape drawn last, for when nothing is signalled
    latest_annotation: str | None = None  # the learner's latest mark, as the tutor was told it
    next_line: str | None = None  # the segment's first sentence the tutor has not said in full

    def trace_fields(self) -> dict:
        return {
            "segment": self.segment.id if self.segment else None,
            "signal_on": self.signal_on.id if self.signal_on else None,
            "last_drawn": self.last_drawn.id if self.last_drawn else None,
            "latest_annotation": self.latest_annotation,
            "next_line": self.next_line,
        }


def question_note(context: QuestionContext, language: str) -> str:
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
    if context.latest_annotation:
        lines.append(
            f"The learner's latest mark on the board: {context.latest_annotation} "
            "The question may be about it."
        )
    lines.append(
        "If the question is about the lesson, answer briefly from the lesson's claims. If it "
        "is outside the lesson, give a short answer. Only when you are not sure of the answer, "
        f'say "{_DONT_KNOW[language]}" rather than invent one.'
    )
    if context.segment and context.next_line:
        # Live, the tutor often went on past sentences it had not said yet.
        lines.append(
            f'Then go on with segment "{context.segment.id}". Go on from this sentence: '
            f'"{context.next_line}". Say it and every step after it; skip none, and do not '
            "start the segment over. Move to another segment only if the learner asks to "
            f"skip or go back: then call {GO_TO_SEGMENT} with learner_asked true."
        )
    elif context.segment:
        lines.append(
            f'Then go on with segment "{context.segment.id}" from the sentence you were '
            "saying. Do not start it over. Move to another segment only if the learner "
            f"asks to skip or go back: then call {GO_TO_SEGMENT} with learner_asked true."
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
