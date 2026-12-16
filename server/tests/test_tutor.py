"""What the tutor is told: the rules that keep it faithful to the lesson (#12).

The live voice model follows these rules; only a live session shows whether it obeys them
(``uv run pytest -m live``). Here we check that every session's instructions carry them.
"""

import pytest
from tizzai.lesson import load_lesson
from tizzai.tutor import another_way, instructions

LESSON = """\
title: Una lección de prueba
language: {language}
thread: Primero vemos la respuesta.
segments:
  - id: respuesta
    idea: El modelo da una respuesta.
    shapes:
      - {{id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}}
    script:
      - say: Empezamos por la respuesta.
        names: respuesta
        cites:
          - {{source: libro, quote: Toda respuesta sale del modelo, where: capítulo 1}}
    check_question: Con tus palabras, ¿de dónde sale la respuesta?
    hints:
      - Mira el rectángulo.
    another_way:
      shapes:
        - {{id: modelo, kind: diamond, label: Modelo, x: 100, y: 400}}
      script:
        - say: El modelo escribe la respuesta.
          names: modelo
          cites:
            - {{source: libro, quote: El modelo escribe cada respuesta, where: capítulo 2}}
sources:
  - {{id: libro, title: Un libro de prueba, file: fuentes/libro.txt}}
"""


def lesson(tmp_path, language="es"):
    path = tmp_path / "prueba.yaml"
    path.write_text(LESSON.format(language=language), encoding="utf-8")
    return load_lesson(path)


def told(tmp_path, language="es") -> str:
    return instructions(lesson(tmp_path, language))


def rules(tmp_path, language="es") -> str:
    """The rules part of the instructions, before the lesson itself."""
    return told(tmp_path, language).split("Lesson:")[0]


def rule(tmp_path, starting: str, language="es") -> str:
    """One rule, from its bullet to the next, on one line."""
    text = rules(tmp_path, language)
    start = text.index(f"- {starting}")
    end = text.find("\n- ", start + 1)
    return " ".join(text[start : end if end != -1 else None].split())


def test_when_teaching_the_tutor_keeps_to_the_lessons_claims_another_way_included(tmp_path):
    """The another way reaches the tutor through answer_missed, not through the steps."""
    teach = rule(tmp_path, "Teach only the lesson's claims")
    assert "steps below" in teach
    assert "answer_missed" in teach
    assert "Add no fact, number, name or example of your own" in teach


@pytest.mark.parametrize(("language", "dont_know"), [("es", "no lo sé"), ("en", "I don't know")])
def test_a_question_outside_the_lesson_gets_a_short_answer_then_back_to_the_thread(
    tmp_path, language, dont_know
):
    outside = rule(tmp_path, "When the learner asks something outside the lesson", language)
    assert "give a short answer" in outside
    assert "go back to the narrative thread where you left it" in outside
    unsure = f'Only when you are not sure of the answer, say "{dont_know}" rather than invent one'
    assert unsure in outside


def test_the_tutor_says_it_does_not_know_only_outside_the_lesson_and_only_when_unsure(tmp_path):
    """The owner's rule (#12) replaced «say I don't know to anything the lesson does not answer»."""
    assert rules(tmp_path).count("no lo sé") == 1
    assert "the lesson's claims do not answer" not in rules(tmp_path)


def test_the_tutor_is_never_given_the_quotes(tmp_path):
    """Quotes back the lesson for its author; the tutor speaks the lesson's own words."""
    said = told(tmp_path)
    assert "Empezamos por la respuesta." in said
    assert "Toda respuesta sale del modelo" not in said
    assert "capítulo 1" not in said


def test_the_tutor_is_never_given_the_quotes_of_another_way(tmp_path):
    """The another way reaches the tutor in answer_missed's result, also without its quotes."""
    result = str(another_way(lesson(tmp_path).segments[0]))
    assert "El modelo escribe la respuesta." in result
    assert "El modelo escribe cada respuesta" not in result
    assert "capítulo 2" not in result
