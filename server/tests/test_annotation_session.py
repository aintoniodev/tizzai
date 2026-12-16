"""Learner annotations in a whole session: the board, the trace and the tutor see them.

The session runs headless; the scripted learner draws on the board after the
tutor's first reply, as a device would send it over the board WebSocket.
"""

import math
from pathlib import Path

from tizzai.lesson import load_lesson
from tizzai.testing import FakeTutor, ScriptedLearner, draw, run_headless_session, say
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


def circle_around_juez() -> dict:
    """A pencil loop around "Juez" (an ellipse centred on (560, 215)), as Excalidraw sends it."""
    points = [
        (130 * math.cos(2 * math.pi * 0.95 * i / 40), 80 * math.sin(2 * math.pi * 0.95 * i / 40))
        for i in range(41)
    ]
    return {
        "id": "lapiz-1",
        "type": "freedraw",
        "x": 690,
        "y": 215,
        "width": 260,
        "height": 160,
        "strokeColor": "#1e1e1e",
        "points": [[x - 130, y] for x, y in points],
        "customData": None,
    }


async def run(tmp_path, *annotations, replies=None):
    tutor = FakeTutor(
        replies=replies
        or [
            [
                draw("respuesta"),
                say("Esta es la respuesta."),
                draw("juez"),
                say("Este es el juez."),
            ],
            [say("Has rodeado el juez.")],
        ]
    )
    session = await run_headless_session(
        load_lesson(LESSON),
        tutor,
        ScriptedLearner(annotates=list(annotations)),
        trace_dir=tmp_path,
    )
    return session, read_trace(session.trace_path), tutor


async def test_a_circle_around_a_shape_is_traced_with_a_description_naming_it(tmp_path):
    _, trace, _ = await run(tmp_path, circle_around_juez())

    [annotation] = [e for e in trace if e["type"] == "annotation"]
    assert annotation["id"] == "lapiz-1"
    assert annotation["encircles"] == ["juez"]
    assert annotation["description"] == 'The learner circled "Juez" (juez).'


async def test_the_tutor_receives_the_description_and_can_answer_it(tmp_path):
    _, trace, tutor = await run(tmp_path, circle_around_juez())

    [note] = tutor.notes
    assert note.startswith('On the board: The learner circled "Juez" (juez).')
    assert "Has rodeado el juez." in [e["text"] for e in trace if e["type"] == "tutor_sentence"]


async def test_the_note_about_a_mark_cannot_pass_for_the_learners_answer(tmp_path):
    """The tutor reads the note once it stops talking, often right after its check question.

    Gemini Live takes every note as a user turn, so the note itself says that the
    learner has not spoken: otherwise the tutor judges the mark as their answer.
    """
    _, _, tutor = await run(tmp_path, circle_around_juez())

    [note] = tutor.notes
    assert "The learner has not said anything" in note
    assert "not an answer" in note


async def test_the_mark_goes_on_the_board_as_the_learners(tmp_path):
    _, trace, _ = await run(tmp_path, circle_around_juez())

    [op] = [
        e["op"] for e in trace if e["type"] == "board_op" and e["op"]["op"] == "annotation-added"
    ]
    assert op["seq"] == 3
    assert op["element"]["id"] == "lapiz-1"
    assert op["element"]["customData"] == {"by": "learner"}
    # Blue, apart from the tutor's dark ink, whatever colour the device sent.
    assert op["element"]["strokeColor"] == "#1971c2"


async def test_a_mark_drawn_before_the_shape_it_circles_names_nothing(tmp_path):
    _, trace, tutor = await run(
        tmp_path,
        circle_around_juez(),
        replies=[[draw("respuesta"), say("Esta es la respuesta.")], []],
    )

    [annotation] = [e for e in trace if e["type"] == "annotation"]
    assert annotation["encircles"] == []
    assert "Juez" not in tutor.notes[0]
