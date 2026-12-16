"""A whole session, run headless against a scripted fake speech-to-speech service.

These tests look at a session from the outside, through the trace it writes.
"""

from pathlib import Path

import pytest
from tizzai.lesson import load_lesson
from tizzai.session import SessionRefused
from tizzai.testing import FakeTutor, ScriptedLearner, draw, run_headless_session, say
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"

# When the tutor's voice and the learner's voice start and stop.
SPEAKING = (
    "tutor_started_speaking",
    "tutor_stopped_speaking",
    "learner_started_speaking",
    "learner_stopped_speaking",
)


def drawn_at(trace, shape_id):
    for event in trace:
        if event["type"] == "board_op" and event["op"].get("shape", {}).get("id") == shape_id:
            return event["t"]
    raise AssertionError(f"shape {shape_id!r} was never drawn")


def sentence_starts(trace):
    return {e["text"]: e["started_at"] for e in trace if e["type"] == "tutor_sentence"}


async def test_each_shape_is_drawn_no_later_than_the_sentence_that_names_it(tmp_path):
    lesson = load_lesson(LESSON)
    tutor = FakeTutor(
        replies=[
            [
                draw("respuesta"),
                say("Empezamos por la respuesta que da el modelo.", seconds=0.1),
                draw("juez"),
                say("Luego, un juez lee esa respuesta y dice si pasa o no.", seconds=0.1),
            ]
        ]
    )

    session = await run_headless_session(lesson, tutor, ScriptedLearner(), trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    starts = sentence_starts(trace)
    assert drawn_at(trace, "respuesta") <= starts["Empezamos por la respuesta que da el modelo."]
    assert (
        drawn_at(trace, "juez") <= starts["Luego, un juez lee esa respuesta y dice si pasa o no."]
    )


async def test_a_shape_drawn_after_its_sentence_shows_as_late_in_the_trace(tmp_path):
    lesson = load_lesson(LESSON)
    tutor = FakeTutor(
        replies=[
            [
                say("Empezamos por la respuesta que da el modelo.", seconds=0.1),
                draw("respuesta"),
            ]
        ]
    )

    session = await run_headless_session(lesson, tutor, ScriptedLearner(), trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    started = sentence_starts(trace)["Empezamos por la respuesta que da el modelo."]
    assert drawn_at(trace, "respuesta") >= started + 0.1


async def test_the_device_receives_each_shape_as_an_ordered_board_operation(tmp_path):
    lesson = load_lesson(LESSON)
    tutor = FakeTutor(replies=[[draw("respuesta"), say("Uno."), draw("juez"), say("Dos.")]])

    session = await run_headless_session(lesson, tutor, ScriptedLearner(), trace_dir=tmp_path)

    assert session.device.board_ops() == [
        {
            "type": "board-op",
            "session": session.trace_path.stem,
            "seq": 1,
            "op": "add-shape",
            "shape": {
                "id": "respuesta",
                "kind": "rectangle",
                "label": "Respuesta",
                "x": 120,
                "y": 160,
            },
        },
        {
            "type": "board-op",
            "session": session.trace_path.stem,
            "seq": 2,
            "op": "add-shape",
            "shape": {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160},
        },
    ]


async def test_a_shape_outside_the_lesson_is_not_drawn(tmp_path):
    lesson = load_lesson(LESSON)
    tutor = FakeTutor(replies=[[draw("unicornio"), say("Esto no existe.")]])

    session = await run_headless_session(lesson, tutor, ScriptedLearner(), trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    assert [e for e in trace if e["type"] == "board_op"] == []
    assert session.device.board_ops() == []


async def test_the_trace_holds_the_whole_session_in_order(tmp_path):
    lesson = load_lesson(LESSON)
    tutor = FakeTutor(
        replies=[
            [draw("respuesta"), say("Esta es la respuesta. ¿Me sigues?")],
            [draw("juez"), say("Bien. Ahora el juez.")],
        ]
    )
    learner = ScriptedLearner(says=["Sí, te sigo."])

    session = await run_headless_session(lesson, tutor, learner, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    assert session.trace_path.parent == tmp_path
    assert [
        (e["type"], e.get("text")) for e in trace if e["type"] not in ("tool_call", *SPEAKING)
    ] == [
        ("session_started", None),
        ("board_op", None),
        ("tutor_sentence", "Esta es la respuesta."),
        ("tutor_sentence", "¿Me sigues?"),
        ("learner_said", "Sí, te sigo."),
        ("board_op", None),
        ("tutor_sentence", "Bien."),
        ("tutor_sentence", "Ahora el juez."),
        ("session_ended", None),
    ]
    times = [e["t"] for e in trace]
    assert times == sorted(times)


async def test_a_session_given_a_broken_lesson_refuses_to_start(tmp_path):
    broken = tmp_path / "lessons" / "sin-pregunta.yaml"
    broken.parent.mkdir()
    broken.write_text(
        LESSON.read_text(encoding="utf-8").replace("    check_question:", "    question:"),
        encoding="utf-8",
    )
    tutor = FakeTutor(replies=[[draw("respuesta"), say("Esto no debería oírse.")]])

    with pytest.raises(SessionRefused):
        await run_headless_session(
            broken, tutor, ScriptedLearner(), trace_dir=tmp_path / "sessions"
        )

    [trace_path] = (tmp_path / "sessions").glob("*.jsonl")
    trace = read_trace(trace_path)
    assert [e["type"] for e in trace] == ["session_refused"]
    assert trace[0]["lesson"] == "sin-pregunta"
    assert trace[0]["problems"] == [
        "segment 'respuesta-y-juez' has an unknown field 'question'",
        "segment 'respuesta-y-juez' has no check question",
    ]
