"""The narrative thread and the segments, as a whole session shows them in its trace.

The fake tutor here is obedient: it does, in order, the numbered steps of the
instructions the session gives it, the way Gemini Live is meant to.
"""

from pathlib import Path

from tizzai.lesson import load_lesson
from tizzai.testing import FakeTutor, ScriptedLearner, run_headless_session
from tizzai.trace import read_trace

JUEZ = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"

TWO_SEGMENTS = """\
title: Dos ideas
language: es
thread: Primero la respuesta, y después quién la juzga.
segments:
  - id: respuesta
    idea: El modelo da una respuesta.
    shapes:
      - {id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}
    script:
      - say: Esto es lo que contesta el modelo.
      - say: Lo dibujo como una caja.
        names: respuesta
    check_question: ¿De dónde sale la respuesta?
    hints:
      - Mira la caja.
    another_way:
      shapes:
        - {id: modelo, kind: diamond, label: Modelo, x: 100, y: 400}
      script:
        - say: El modelo escribe la caja.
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
"""

# When the tutor's voice and the learner's voice start and stop.
SPEAKING = (
    "tutor_started_speaking",
    "tutor_stopped_speaking",
    "learner_started_speaking",
    "learner_stopped_speaking",
)


def sentences(trace):
    return [e for e in trace if e["type"] == "tutor_sentence"]


async def test_the_tutor_opens_with_the_narrative_threads_sentence(tmp_path):
    lesson = load_lesson(JUEZ)

    session = await run_headless_session(
        lesson, FakeTutor.obedient(), ScriptedLearner(says=["Decide si pasa."]), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    assert (
        sentences(trace)[0]["text"]
        == "Un juez LLM lee la respuesta de un modelo y dice si pasa o no."
    )
    first_draw = next(e["t"] for e in trace if e["type"] == "board_op")
    assert sentences(trace)[0]["started_at"] < first_draw


async def test_each_segment_closes_with_its_check_question_and_waits_for_the_learner(tmp_path):
    lesson = load_lesson(JUEZ)

    session = await run_headless_session(
        lesson, FakeTutor.obedient(), ScriptedLearner(says=["Decide si pasa."]), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    said = [
        (e["type"], e.get("text")) for e in trace if e["type"] in ("tutor_sentence", "learner_said")
    ]
    question = said.index(
        ("tutor_sentence", "Con tus palabras, ¿qué hace el juez con la respuesta del modelo?")
    )
    assert said[question + 1] == ("learner_said", "Decide si pasa.")


async def test_the_trace_records_when_each_segment_starts_and_ends(tmp_path):
    path = tmp_path / "dos-ideas.yaml"
    path.write_text(TWO_SEGMENTS, encoding="utf-8")
    learner = ScriptedLearner(says=["Del modelo.", "Dice si pasa."])

    session = await run_headless_session(
        path, FakeTutor.obedient(), learner, trace_dir=tmp_path / "sessions"
    )

    trace = read_trace(session.trace_path)
    marks = [
        (e["type"], e.get("segment"), e.get("text"))
        for e in trace
        if e["type"] not in ("tool_call", *SPEAKING)
    ]
    assert marks == [
        ("session_started", None, None),
        ("tutor_sentence", None, "Primero la respuesta, y después quién la juzga."),
        ("segment_started", "respuesta", None),
        ("tutor_sentence", None, "Esto es lo que contesta el modelo."),
        ("board_op", None, None),
        ("tutor_sentence", None, "Lo dibujo como una caja."),
        ("check_question", "respuesta", None),
        ("tutor_sentence", None, "¿De dónde sale la respuesta?"),
        ("learner_said", None, "Del modelo."),
        ("segment_ended", "respuesta", None),
        ("segment_started", "juez", None),
        ("board_op", None, None),
        ("tutor_sentence", None, "Aquí entra el juez."),
        ("check_question", "juez", None),
        ("tutor_sentence", None, "¿Qué hace el juez?"),
        ("learner_said", None, "Dice si pasa."),
        ("segment_ended", "juez", None),
        ("recap_started", None, None),
        ("board_op", None, None),
        ("tutor_sentence", None, "El modelo da una respuesta."),
        ("tutor_sentence", None, "Un juez lee la respuesta y dice si pasa."),
        ("tutor_sentence", None, "Primero la respuesta, y después quién la juzga."),
        ("session_ended", None, None),
    ]
    times = [e["t"] for e in trace]
    assert times == sorted(times)


async def test_the_first_lesson_runs_whole_in_a_session(tmp_path):
    lesson = load_lesson(Path(__file__).parents[2] / "lessons" / "validar-un-juez.yaml")
    answers = [f"Respuesta {n}." for n in range(1, len(lesson.segments) + 1)]

    session = await run_headless_session(
        lesson, FakeTutor.obedient(), ScriptedLearner(says=answers), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    assert sentences(trace)[0]["text"] == lesson.thread
    assert [e["segment"] for e in trace if e["type"] == "segment_started"] == [
        "etiquetas-humanas",
        "tasa-de-verdaderos-positivos",
        "tasa-de-verdaderos-negativos",
        "tasa-sesgada",
        "corregir-la-tasa",
    ]
    said = [e.get("text") for e in trace if e["type"] in ("tutor_sentence", "learner_said")]
    for segment, answer in zip(lesson.segments, answers, strict=True):
        assert said[said.index(segment.check_question) + 1] == answer

    drawn = [
        e["op"]["shape"]["id"] for e in trace if e["type"] == "board_op" and "shape" in e["op"]
    ]
    assert set(drawn) == {shape.id for seg in lesson.segments for shape in seg.shapes}
    for seg in lesson.segments:
        for line in seg.script:
            if line.names:
                spoken = next(e["t"] for e in sentences(trace) if e["text"] == line.say)
                assert any(
                    e["t"] <= spoken
                    for e in trace
                    if e["type"] == "board_op" and e["op"].get("shape", {}).get("id") == line.names
                ), f"{line.names!r} is not on the board when the tutor says {line.say!r}"
    assert trace[-1]["type"] == "session_ended"
