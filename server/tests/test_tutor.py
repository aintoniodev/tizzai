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


@pytest.mark.parametrize(("language", "dont_know"), [("es", "no lo sé"), ("en", "I don't know")])
def test_the_tutor_keeps_to_the_lessons_claims_and_says_it_does_not_know_outside_them(
    tmp_path, language, dont_know
):
    rules = told(tmp_path, language).split("Lesson:")[0]
    assert "Teach only the lesson's claims" in rules
    assert f'say "{dont_know}"' in rules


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
