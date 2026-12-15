"""The lesson checker: a broken lesson never reaches a learner.

Lessons are written to temporary folders here, as YAML text, the way an author writes them.
"""

import textwrap

import pytest
from tizzai.lesson import Cite, LessonError, Source, load_lesson

GOOD = """\
title: Una lección de prueba
language: es
thread: Primero vemos la respuesta y luego quién la juzga.
segments:
  - id: respuesta
    idea: El modelo da una respuesta.
    shapes:
      - {id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}
    script:
      - say: Empezamos por la respuesta.
        names: respuesta
    check_question: Con tus palabras, ¿de dónde sale la respuesta?
    hints:
      - Mira el rectángulo.
  - id: juez
    idea: Un juez lee la respuesta y dice si pasa.
    shapes:
      - {id: juez, kind: ellipse, label: Juez, x: 400, y: 100}
    script:
      - say: El juez lee la respuesta.
        names: juez
      - say: Y la respuesta sigue ahí.
        names: respuesta
    check_question: ¿Qué hace el juez con la respuesta?
    hints:
      - Piensa en lo que entra en el juez.
      - Y en lo que sale de él.
"""


def write(tmp_path, text, name="prueba"):
    path = tmp_path / f"{name}.yaml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def problems_of(tmp_path, text):
    with pytest.raises(LessonError) as refused:
        load_lesson(write(tmp_path, text))
    return refused.value.problems


def test_a_good_lesson_loads_with_its_file_name_as_its_id(tmp_path):
    lesson = load_lesson(write(tmp_path, GOOD, name="juez-de-prueba"))
    assert lesson.id == "juez-de-prueba"
    assert lesson.thread == "Primero vemos la respuesta y luego quién la juzga."
    assert [s.id for s in lesson.segments] == ["respuesta", "juez"]
    assert lesson.segments[1].check_question == "¿Qué hace el juez con la respuesta?"
    assert lesson.segments[1].hints == (
        "Piensa en lo que entra en el juez.",
        "Y en lo que sale de él.",
    )


def test_a_segment_without_a_check_question_is_rejected(tmp_path):
    broken = GOOD.replace("    check_question: ¿Qué hace el juez con la respuesta?\n", "")
    assert problems_of(tmp_path, broken) == ["segment 'juez' has no check question"]


def test_a_segment_without_hints_is_rejected(tmp_path):
    broken = GOOD.replace("    hints:\n      - Mira el rectángulo.\n", "")
    assert problems_of(tmp_path, broken) == ["segment 'respuesta' has no hints"]


def test_an_empty_list_of_hints_is_rejected(tmp_path):
    broken = GOOD.replace("    hints:\n      - Mira el rectángulo.\n", "    hints: []\n")
    assert problems_of(tmp_path, broken) == ["segment 'respuesta' has no hints"]


def test_a_reference_to_a_shape_that_is_not_defined_is_rejected(tmp_path):
    broken = GOOD.replace(
        "names: respuesta\n    check_question: ¿Qué", "names: rubrica\n    check_question: ¿Qué"
    )
    assert problems_of(tmp_path, broken) == [
        "segment 'juez' names shape 'rubrica', which is not defined"
    ]


def test_a_reference_to_a_shape_defined_only_in_a_later_segment_is_rejected(tmp_path):
    broken = GOOD.replace(
        "      - say: Empezamos por la respuesta.\n        names: respuesta\n",
        "      - say: Empezamos por el juez.\n        names: juez\n",
    )
    assert problems_of(tmp_path, broken) == [
        "segment 'respuesta' names shape 'juez', which is not defined"
    ]


def test_an_unknown_language_is_rejected(tmp_path):
    broken = GOOD.replace("language: es", "language: klingon")
    assert problems_of(tmp_path, broken) == ["unknown language 'klingon'; use one of: es, en"]


def test_every_problem_is_reported_at_once(tmp_path):
    broken = GOOD.replace("language: es", "language: xx").replace(
        "    check_question: ¿Qué hace el juez con la respuesta?\n", ""
    )
    assert problems_of(tmp_path, broken) == [
        "unknown language 'xx'; use one of: es, en",
        "segment 'juez' has no check question",
    ]


def test_an_idea_of_more_than_one_sentence_is_rejected(tmp_path):
    broken = GOOD.replace(
        "idea: El modelo da una respuesta.", "idea: El modelo da una respuesta. Y luego otra."
    )
    assert problems_of(tmp_path, broken) == [
        "segment 'respuesta' must state its idea in one sentence"
    ]


def test_a_missing_narrative_thread_is_rejected(tmp_path):
    broken = GOOD.replace("thread: Primero vemos la respuesta y luego quién la juzga.\n", "")
    assert problems_of(tmp_path, broken) == ["the lesson has no narrative thread"]


def test_a_misspelt_field_is_rejected_rather_than_ignored(tmp_path):
    broken = GOOD.replace("    hints:\n      - Mira", "    hint:\n      - Mira")
    assert problems_of(tmp_path, broken) == [
        "segment 'respuesta' has an unknown field 'hint'",
        "segment 'respuesta' has no hints",
    ]


def test_an_unknown_shape_kind_is_rejected(tmp_path):
    broken = GOOD.replace("kind: ellipse", "kind: hexagon")
    assert problems_of(tmp_path, broken) == [
        "shape 'juez' has unknown kind 'hexagon'; use one of: rectangle, ellipse, diamond"
    ]


def test_a_shape_id_used_twice_is_rejected(tmp_path):
    broken = GOOD.replace("{id: juez, kind: ellipse", "{id: respuesta, kind: ellipse").replace(
        "names: juez", "names: respuesta"
    )
    assert problems_of(tmp_path, broken) == ["shape id 'respuesta' is defined twice"]


def test_a_segment_that_draws_nothing_is_rejected(tmp_path):
    broken = GOOD.replace(
        "    shapes:\n      - {id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}\n",
        "    shapes: []\n",
    ).replace("        names: respuesta\n    check_question: Con", "    check_question: Con")
    assert "segment 'respuesta' draws no shape" in problems_of(tmp_path, broken)


def test_a_file_that_is_not_yaml_is_rejected(tmp_path):
    assert problems_of(tmp_path, "title: [sin cerrar\n")[0].startswith("not valid YAML")


def test_every_lesson_in_the_repository_passes_the_checker():
    from pathlib import Path

    public = sorted((Path(__file__).parents[2] / "lessons").glob("*.yaml"))
    assert public
    for path in public:
        load_lesson(path)


SOURCES = """\
sources:
  - title: Evals for AI Engineers
    author: Shreya Shankar y Hamel Husain
  - title: Una página sobre jueces
    url: https://example.org/jueces
"""


def test_a_lesson_lists_its_sources(tmp_path):
    lesson = load_lesson(write(tmp_path, GOOD + SOURCES))
    assert lesson.sources == (
        Source(title="Evals for AI Engineers", author="Shreya Shankar y Hamel Husain"),
        Source(title="Una página sobre jueces", url="https://example.org/jueces"),
    )


def test_a_source_without_a_title_is_rejected(tmp_path):
    broken = GOOD + SOURCES.replace("  - title: Una página sobre jueces\n    url", "  - url")
    assert problems_of(tmp_path, broken) == ["source 2 has no title"]


def test_a_misspelt_source_field_is_rejected(tmp_path):
    broken = GOOD + SOURCES.replace("author:", "autor:")
    assert problems_of(tmp_path, broken) == ["source 1 has an unknown field 'autor'"]


def test_sources_must_be_a_list(tmp_path):
    assert problems_of(tmp_path, GOOD + "sources: un libro\n") == [
        "sources must be a list of sources, each with a title"
    ]


# A sentence may cite the quotes that back its claim (#12). Whether a quote is really in
# its source is `tizzai-check`'s job (test_check.py); a session only needs a well-formed file.

CITED = (
    GOOD.replace(
        "      - say: El juez lee la respuesta.\n        names: juez\n",
        "      - say: El juez lee la respuesta.\n        names: juez\n"
        "        cites:\n"
        "          - {source: libro, quote: El juez lee cada respuesta, where: capítulo 2}\n",
    )
    + "sources:\n  - {id: libro, title: Un libro de prueba, file: fuentes/libro.txt}\n"
)


def test_a_sentence_cites_a_quote_from_a_source(tmp_path):
    lesson = load_lesson(write(tmp_path, CITED))
    assert lesson.segments[1].script[0].cites == (
        Cite(source="libro", quote="El juez lee cada respuesta", where="capítulo 2"),
    )
    assert lesson.sources == (
        Source(title="Un libro de prueba", id="libro", file="fuentes/libro.txt"),
    )


def test_a_quote_from_a_source_the_lesson_does_not_list_is_rejected(tmp_path):
    broken = CITED.replace("{source: libro,", "{source: otro,")
    assert problems_of(tmp_path, broken) == [
        "segment 'juez' cites source 'otro', which the lesson does not list"
    ]


def test_a_citation_without_a_quote_is_rejected(tmp_path):
    broken = CITED.replace(" quote: El juez lee cada respuesta,", "")
    assert problems_of(tmp_path, broken) == ["segment 'juez' cites source 'libro' with no quote"]


def test_a_misspelt_citation_field_is_rejected(tmp_path):
    broken = CITED.replace("where:", "donde:")
    assert problems_of(tmp_path, broken) == [
        "a citation in segment 'juez' has an unknown field 'donde'"
    ]


def test_citations_must_be_a_list(tmp_path):
    broken = CITED.replace(
        "          - {source: libro, quote: El juez lee cada respuesta, where: capítulo 2}\n",
        "          libro\n",
    )
    assert problems_of(tmp_path, broken) == [
        "segment 'juez' has a sentence whose cites is not a list of quotes, each with a source"
    ]


def test_two_sources_with_the_same_id_are_rejected(tmp_path):
    broken = CITED + "  - {id: libro, title: Otro libro}\n"
    assert problems_of(tmp_path, broken) == ["source id 'libro' is used twice"]
