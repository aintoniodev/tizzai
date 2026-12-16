"""Check questions, hints and moving between segments, as a whole session's trace shows them.

The fake tutor is obedient: it follows the numbered steps of the instructions the
session gives it, and does what the session's tools tell it. The scripted learner
says, for each answer, whether it hits or misses the idea, as Gemini Live would judge it.
"""

from tizzai.checks import one_check_question_per_segment
from tizzai.testing import (
    Call,
    FakeTutor,
    ScriptedLearner,
    go_back,
    go_to,
    miss,
    run_headless_session,
    say,
    skip,
)
from tizzai.trace import read_trace

THREE_SEGMENTS = """\
title: Tres ideas
language: es
thread: La respuesta pasa por un juez, y el juez se valida.
segments:
  - id: respuesta
    idea: El modelo da una respuesta.
    shapes:
      - {id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}
    script:
      - say: Lo dibujo como una caja.
        names: respuesta
    check_question: ¿De dónde sale la respuesta?
    hints:
      - Mira la caja.
      - Piensa en quién escribe.
    another_way:
      shapes:
        - {id: modelo, kind: diamond, label: Modelo, x: 100, y: 400}
      script:
        - say: Míralo de otro modo.
        - say: El modelo escribe y de ahí sale la caja.
          names: modelo
  - id: juez
    idea: Un juez lee la respuesta y dice si pasa.
    shapes:
      - {id: juez, kind: ellipse, label: Juez, x: 400, y: 100}
    script:
      - say: Aquí entra el juez.
        names: juez
    check_question: ¿Qué hace el juez?
    hints:
      - Piensa en lo que sale del juez.
    another_way:
      shapes:
        - {id: sello, kind: rectangle, label: Sello, x: 400, y: 400}
      script:
        - say: El juez pone un sello.
          names: sello
  - id: etiquetas
    idea: Las etiquetas humanas dicen si el juez acierta.
    shapes:
      - {id: etiquetas, kind: rectangle, label: Etiquetas, x: 700, y: 100}
    script:
      - say: Una persona etiqueta las mismas respuestas.
        names: etiquetas
    check_question: ¿Para qué sirven las etiquetas?
    hints:
      - Compara la etiqueta con lo que dice el juez.
    another_way:
      shapes:
        - {id: comparar, kind: diamond, label: Comparar, x: 700, y: 400}
      script:
        - say: Ponemos al juez y a la persona lado a lado.
          names: comparar
"""


def lesson_file(tmp_path, text=THREE_SEGMENTS):
    path = tmp_path / "tres-ideas.yaml"
    path.write_text(text, encoding="utf-8")
    return path


async def run(tmp_path, *says):
    session = await run_headless_session(
        lesson_file(tmp_path),
        FakeTutor.obedient(),
        ScriptedLearner(says=list(says)),
        trace_dir=tmp_path / "sessions",
    )
    return read_trace(session.trace_path)


async def test_each_segment_of_a_session_has_exactly_one_check_question(tmp_path):
    trace = await run(tmp_path, "Del modelo.", "Dice si pasa.", "Para ver si acierta.")

    asked = [e["segment"] for e in trace if e["type"] == "check_question"]
    assert asked == ["respuesta", "juez", "etiquetas"]
    assert one_check_question_per_segment(trace) == []


def test_the_check_finds_a_segment_asked_twice_and_one_never_asked():
    trace = [
        {"t": 0.0, "type": "session_started"},
        {"t": 0.1, "type": "segment_started", "segment": "respuesta"},
        {"t": 0.2, "type": "check_question", "segment": "respuesta"},
        {"t": 0.3, "type": "check_question", "segment": "respuesta"},
        {"t": 0.4, "type": "segment_ended", "segment": "respuesta"},
        {"t": 0.5, "type": "segment_started", "segment": "juez"},
        {"t": 0.6, "type": "segment_ended", "segment": "juez"},
        {"t": 0.7, "type": "session_ended"},
    ]

    assert one_check_question_per_segment(trace) == [
        "segment 'respuesta' asked its check question 2 times",
        "segment 'juez' never asked its check question",
    ]


def between_answers(trace, answer):
    """What happened after the learner said ``answer``, until they spoke again."""
    start = next(
        i for i, e in enumerate(trace) if e.get("text") == answer and e["type"] == "learner_said"
    )
    end = next(
        (i for i, e in enumerate(trace[start + 1 :], start + 1) if e["type"] == "learner_said"),
        len(trace),
    )
    shown = (
        "tutor_sentence",
        "hint",
        "another_way",
        "segment_started",
        "segment_ended",
        "board_op",
    )
    return [e for e in trace[start + 1 : end] if e["type"] in shown]


def what(events):
    return [
        (e["type"], e.get("text") or e.get("segment") or e.get("op", {}).get("shape", {}).get("id"))
        for e in events
    ]


async def test_a_missed_answer_gets_a_hint_and_not_the_answer(tmp_path):
    trace = await run(
        tmp_path, miss("Ni idea."), "Del modelo.", "Dice si pasa.", "Para ver si acierta."
    )

    assert what(between_answers(trace, "Ni idea.")) == [
        ("hint", "Mira la caja."),
        ("tutor_sentence", "Mira la caja."),
    ]
    assert one_check_question_per_segment(trace) == []


async def test_a_second_miss_explains_the_idea_another_way_with_new_shapes(tmp_path):
    trace = await run(
        tmp_path,
        miss("Ni idea."),
        miss("Del juez."),
        "Del modelo.",
        "Dice si pasa.",
        "Para ver si acierta.",
    )

    assert what(between_answers(trace, "Del juez.")) == [
        ("another_way", "respuesta"),
        ("tutor_sentence", "Míralo de otro modo."),
        ("board_op", "modelo"),
        ("tutor_sentence", "El modelo escribe y de ahí sale la caja."),
    ]
    drawn_before = [
        e["op"]["shape"]["id"]
        for e in trace[: trace.index(next(e for e in trace if e["type"] == "another_way"))]
        if e["type"] == "board_op"
    ]
    assert "modelo" not in drawn_before
    assert one_check_question_per_segment(trace) == []


def segment_marks(trace):
    return [
        (e["type"], e["segment"], e.get("learner_asked", False))
        for e in trace
        if e["type"] in ("segment_started", "segment_ended")
    ]


async def test_saying_skip_moves_the_session_on_to_the_next_segment(tmp_path):
    trace = await run(
        tmp_path, skip("Esto ya me lo sé, sigue."), "Dice si pasa.", "Para ver si acierta."
    )

    assert segment_marks(trace) == [
        ("segment_started", "respuesta", False),
        ("segment_ended", "respuesta", True),
        ("segment_started", "juez", True),
        ("segment_ended", "juez", False),
        ("segment_started", "etiquetas", False),
        ("segment_ended", "etiquetas", False),
    ]
    after_skip = what(between_answers(trace, "Esto ya me lo sé, sigue."))
    assert after_skip[:3] == [
        ("segment_ended", "respuesta"),
        ("segment_started", "juez"),
        ("board_op", "juez"),
    ]


async def test_saying_go_back_returns_to_an_earlier_segment_and_gives_it_again(tmp_path):
    trace = await run(
        tmp_path,
        "Del modelo.",
        go_back("¿Puedes volver a lo de la respuesta?", to="respuesta"),
        "Del modelo.",
        "Dice si pasa.",
        "Para ver si acierta.",
    )

    assert segment_marks(trace) == [
        ("segment_started", "respuesta", False),
        ("segment_ended", "respuesta", False),
        ("segment_started", "juez", False),
        ("segment_ended", "juez", True),
        ("segment_started", "respuesta", True),
        ("segment_ended", "respuesta", False),
        ("segment_started", "juez", False),
        ("segment_ended", "juez", False),
        ("segment_started", "etiquetas", False),
        ("segment_ended", "etiquetas", False),
    ]
    assert one_check_question_per_segment(trace) == []


async def test_the_recap_shows_the_whole_board_and_ties_the_ideas_together(tmp_path):
    session = await run_headless_session(
        lesson_file(tmp_path),
        FakeTutor.obedient(),
        ScriptedLearner(says=["Del modelo.", "Dice si pasa.", "Para ver si acierta."]),
        trace_dir=tmp_path / "sessions",
    )

    trace = read_trace(session.trace_path)
    assert what(between_answers(trace, "Para ver si acierta.")) == [
        ("segment_ended", "etiquetas"),
        ("board_op", None),
        ("tutor_sentence", "El modelo da una respuesta."),
        ("tutor_sentence", "Un juez lee la respuesta y dice si pasa."),
        ("tutor_sentence", "Las etiquetas humanas dicen si el juez acierta."),
        ("tutor_sentence", "La respuesta pasa por un juez, y el juez se valida."),
    ]
    recap = next(e for e in trace if e["type"] == "recap_started")
    fit = next(e for e in trace if e["type"] == "board_op" and e["t"] >= recap["t"])
    assert fit["op"] == {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 4,
        "op": "fit-board",
    }
    assert session.device.board_ops()[-1] == fit["op"]


async def test_after_a_hint_or_the_other_way_the_tutor_is_told_to_report_a_new_miss_first(
    tmp_path,
):
    tutor = FakeTutor.obedient()
    await run_headless_session(
        lesson_file(tmp_path),
        tutor,
        ScriptedLearner(says=[miss("No tengo ni idea."), miss("¿Escribe otra respuesta?")]),
        trace_dir=tmp_path / "sessions",
    )

    told = [result["next"] for name, result in tutor.results if name == "answer_missed"]
    assert len(told) == 2  # the hint, then the other way
    for next_step in told:
        assert 'first call answer_missed with segment_id "respuesta"' in next_step
        assert "A guess phrased as a question is still an answer." in next_step


async def test_a_miss_reported_again_before_the_learner_speaks_again_is_refused(tmp_path):
    # Live, Gemini once reported the same missed answer three times in a row.
    missed = Call("answer_missed", {"segment_id": "respuesta"})
    tutor = FakeTutor(
        replies=[
            [go_to("respuesta"), say("¿De dónde sale la respuesta?")],
            [missed, missed, say("Mira la caja.")],
            [missed, say("Míralo de otro modo.")],
        ]
    )

    session = await run_headless_session(
        lesson_file(tmp_path),
        tutor,
        ScriptedLearner(says=[miss("No sé."), miss("¿De la caja?")]),
        trace_dir=tmp_path / "sessions",
    )

    trace = read_trace(session.trace_path)
    assert [e["misses"] for e in trace if e["type"] == "answer_missed"] == [1, 2]
    [refused] = [e for e in trace if e["type"] == "tool_refused"]
    assert refused["name"] == "answer_missed"
