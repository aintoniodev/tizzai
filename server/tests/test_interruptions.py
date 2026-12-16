"""Interruptions: the learner speaks while the tutor speaks, as a whole session's trace shows it.

The fake speech-to-speech service plays Gemini Live's part: it notices the learner
a little after they start speaking, cancels the reply in progress, and answers once
they stop. The scripted learner interrupts at a given time into the tutor's reply.
"""

import math
from pathlib import Path

from tizzai.checks import interruptions
from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeTutor,
    ScriptedLearner,
    draw,
    go_to,
    interrupt,
    run_headless_session,
    say,
    signal,
    skip,
)
from tizzai.trace import read_trace

JUEZ = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"
VALIDAR = Path(__file__).parents[2] / "lessons" / "validar-un-juez.yaml"


async def run(tmp_path, tutor, *says):
    session = await run_headless_session(
        load_lesson(JUEZ), tutor, ScriptedLearner(says=list(says)), trace_dir=tmp_path
    )
    return session, read_trace(session.trace_path)


async def test_the_voice_stops_within_300_ms_of_the_learner_starting_to_speak(tmp_path):
    tutor = FakeTutor(
        replies=[[draw("respuesta"), say("Empezamos por la respuesta que da el modelo.", 1.0)]],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    session, trace = await run(
        tmp_path, tutor, interrupt("¿Qué respuesta?", during="Empezamos", seconds=0.4)
    )

    [found] = interruptions(trace)
    assert found.voice_stopped is not None
    assert found.stop_latency >= 0
    # Timed by the voice the learner hears over their own, not by the wall clock, which
    # a busy machine stretches. test_checks times the trace's measure on fixed times.
    assert session.device.voice_over_learner <= 0.3


async def test_the_answer_starts_within_1_s_of_the_learner_stopping(tmp_path):
    tutor = FakeTutor(
        replies=[[say("Empezamos por la respuesta que da el modelo.", 1.0)]],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    _, trace = await run(
        tmp_path, tutor, interrupt("¿Qué respuesta?", during="Empezamos", seconds=0.4)
    )

    [found] = interruptions(trace)
    assert found.answer_started is not None
    assert 0 < found.answer_latency <= 1.0
    answer = next(e for e in trace if e["type"] == "tutor_sentence" and e["t"] > found.at)
    assert answer["text"] == "Es lo que contesta el modelo."


async def test_after_the_answer_the_session_resumes_at_the_same_segment(tmp_path):
    tutor = FakeTutor.obedient(
        sentence_seconds=0.3, answers=[[say("El juez es otro modelo.", 0.2)]]
    )

    # Cut the segment's second sentence, which names the judge.
    _, trace = await run(
        tmp_path, tutor, interrupt("¿Quién es el juez?", during="Luego, un juez"), "Decide si pasa."
    )

    [found] = interruptions(trace)
    assert found.segment == "respuesta-y-juez"
    assert found.resumed_segment == "respuesta-y-juez"
    after = [e["text"] for e in trace if e["type"] == "tutor_sentence" and e["t"] > found.at]
    assert after[:2] == [
        "El juez es otro modelo.",
        "Luego, un juez lee esa respuesta y dice si pasa o no.",
    ]
    # The segment closes with its check question; the recap (#5) follows the learner's answer.
    assert "Con tus palabras, ¿qué hace el juez con la respuesta del modelo?" in after
    assert [e["segment"] for e in trace if e["type"] == "segment_started"] == ["respuesta-y-juez"]


def ops_of(trace):
    return [e for e in trace if e["type"] == "board_op"]


async def test_an_interruption_freezes_the_board_until_the_answer_starts(tmp_path):
    tutor = FakeTutor(
        replies=[[draw("respuesta"), say("Empezamos por la respuesta que da el modelo.", 1.0)]],
        answers=[[signal("respuesta"), say("Es lo que contesta el modelo.", 0.3)]],
    )

    session, trace = await run(tmp_path, tutor, interrupt("¿Qué respuesta?", during="Empezamos"))

    [found] = interruptions(trace)
    assert [op["op"] for op in session.device.board_ops()] == [
        "add-shape",
        "freeze",
        "unfreeze",
        "signal",
    ]
    freeze, unfreeze = ops_of(trace)[1:3]
    assert freeze["op"]["reason"] == "interruption"
    assert 0 <= freeze["t"] - found.at <= 0.05
    assert unfreeze["t"] >= found.learner_stopped


async def test_the_question_reaches_the_tutor_with_the_segment_and_the_shape_under_the_signal(
    tmp_path,
):
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                draw("respuesta"),
                draw("juez"),
                signal("respuesta"),
                say("La respuesta es lo que el juez va a leer.", 1.0),
            ]
        ],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    _, trace = await run(tmp_path, tutor, interrupt("¿Qué respuesta?", during="La respuesta es"))

    [context] = [e for e in trace if e["type"] == "question_context"]
    assert context["segment"] == "respuesta-y-juez"
    assert context["signal_on"] == "respuesta"
    [note] = tutor.notes
    assert '"respuesta-y-juez"' in note
    assert "Un juez LLM evalúa la respuesta de otro modelo." in note
    assert '"respuesta"' in note and '"Respuesta"' in note
    [found] = interruptions(trace)
    assert found.at <= context["t"] < found.learner_stopped


async def test_the_question_reaches_the_tutor_with_the_first_sentence_it_has_not_said(tmp_path):
    # Live, the tutor often went on past sentences it had not said yet.
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                draw("respuesta"),
                draw("juez"),
                say("Empezamos por la respuesta que da el modelo.", 0.2),
                say("Luego, un juez lee esa respuesta y dice si pasa o no.", 1.0),
            ]
        ],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    _, trace = await run(tmp_path, tutor, interrupt("¿Qué respuesta?", during="Luego, un juez"))

    [context] = [e for e in trace if e["type"] == "question_context"]
    assert context["next_line"] == "Luego, un juez lee esa respuesta y dice si pasa o no."
    [note] = tutor.notes
    assert 'Go on from this sentence: "Luego, un juez lee esa respuesta y dice si pasa o no."' in (
        note
    )


async def test_a_question_outside_the_lesson_gets_a_short_answer_then_the_lesson_goes_on(
    tmp_path,
):
    # The owner's rule: a short answer, then back to the narrative thread where it left off.
    tutor = FakeTutor.obedient(
        sentence_seconds=0.3,
        answers=[[say("Madrid.", 0.2), say("Vuelvo a la lección.", 0.2)]],
    )

    _, trace = await run(
        tmp_path,
        tutor,
        interrupt("¿Cuál es la capital de España?", during="Luego, un juez"),
        "Decide si pasa.",
    )

    # The tutor is told to answer briefly, and to say «no lo sé» only when unsure.
    [note] = tutor.notes
    assert "If the question is about the lesson, answer briefly from the lesson's claims." in note
    assert "is outside the lesson, give a short answer" in note
    assert 'Only when you are not sure of the answer, say "no lo sé"' in note
    [found] = interruptions(trace)
    after = [e["text"] for e in trace if e["type"] == "tutor_sentence" and e["t"] > found.at]
    assert after[:3] == [
        "Madrid.",
        "Vuelvo a la lección.",
        "Luego, un juez lee esa respuesta y dice si pasa o no.",
    ]
    assert found.resumed_segment == found.segment == "respuesta-y-juez"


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
        "points": [[x - 130, y] for x, y in points],
    }


async def test_a_question_after_the_learner_circles_a_shape_reaches_the_tutor_with_that_mark(
    tmp_path,
):
    tutor = FakeTutor(
        replies=[
            [
                draw("respuesta"),
                say("Esta es la respuesta."),
                draw("juez"),
                say("Este es el juez."),
            ],
            [say("Has rodeado el juez."), say("Ahora sigo con el juez y su decisión.", 1.0)],
        ],
        answers=[[say("Es el que decide.", 0.2)]],
    )
    learner = ScriptedLearner(
        annotates=[circle_around_juez()], says=[interrupt("¿Qué hace este?", during="Ahora sigo")]
    )

    session = await run_headless_session(load_lesson(JUEZ), tutor, learner, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    [context] = [e for e in trace if e["type"] == "question_context"]
    assert context["latest_annotation"] == 'The learner circled "Juez" (juez).'
    board_note, question = tutor.notes
    assert board_note.startswith("On the board:")
    assert 'The learner circled "Juez" (juez).' in question


async def test_skip_said_during_an_interruption_moves_on_as_the_learner_asked_and_unfreezes(
    tmp_path,
):
    tutor = FakeTutor.obedient(sentence_seconds=0.3)

    session = await run_headless_session(
        load_lesson(VALIDAR),
        tutor,
        ScriptedLearner(
            says=[interrupt(skip("Esto ya me lo sé, sigue."), during="Una persona los lee")]
        ),
        trace_dir=tmp_path,
    )

    trace = read_trace(session.trace_path)
    marks = [
        (e["type"], e["segment"], e.get("learner_asked", False))
        for e in trace
        if e["type"] in ("segment_started", "segment_ended")
    ]
    assert marks[:3] == [
        ("segment_started", "etiquetas-humanas", False),
        ("segment_ended", "etiquetas-humanas", True),
        ("segment_started", "tasa-de-verdaderos-positivos", True),
    ]
    [found] = interruptions(trace)
    assert found.segment == "etiquetas-humanas"
    # The go_to_segment call the learner asked for ends the freeze.
    moved = next(
        i
        for i, e in enumerate(trace)
        if e["type"] == "tool_call" and e["arguments"].get("learner_asked") is True
    )
    unfreeze = next(
        i for i, e in enumerate(trace) if e["type"] == "board_op" and e["op"]["op"] == "unfreeze"
    )
    assert moved < unfreeze < moved + 3
    assert session.device.board_ops()[-1]["op"] != "freeze"
