"""`tizzai-check`: the command a lesson author (or the lesson skill) runs on a lesson file.

It runs the same checker a session runs, and adds what an author owes on top: sources,
and, for a private lesson, a place outside the repository (ADR-0004).
"""

import subprocess
import tempfile
from pathlib import Path

import pytest
from tizzai.check import main
from tizzai.config import REPO_ROOT

LESSON = """\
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
    another_way:
      shapes:
        - {id: modelo, kind: diamond, label: Modelo, x: 100, y: 400}
      script:
        - say: El modelo escribe la respuesta.
          names: modelo
sources:
  - title: Un libro de prueba
"""


def write(folder: Path, text: str, name: str = "prueba") -> Path:
    path = folder / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_good_lesson_passes(tmp_path, capsys):
    assert main([str(write(tmp_path, LESSON))]) == 0
    assert capsys.readouterr().out == f"ok prueba ({tmp_path / 'prueba.yaml'})\n"


def test_a_broken_lesson_fails_with_every_problem(tmp_path, capsys):
    broken = LESSON.replace("    hints:\n      - Mira el rectángulo.\n", "").replace(
        "language: es", "language: fr"
    )
    assert main([str(write(tmp_path, broken))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - unknown language 'fr'; use one of: es, en\n"
        "  - segment 'respuesta' has no hints\n"
    )


def test_a_lesson_naming_a_list_or_citing_a_mapping_is_broken_not_a_crash(tmp_path, capsys):
    cites = "          cites:\n            - {source: {id: libro}, quote: Hola.}\n"
    odd = LESSON.replace("        names: respuesta\n", "        names: [respuesta]\n").replace(
        "          names: modelo\n", "          names: modelo\n" + cites
    )
    assert main([str(write(tmp_path, odd))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - segment 'respuesta' names shape ['respuesta'], which is not defined\n"
        "  - the another_way of segment 'respuesta' cites source {'id': 'libro'}, "
        "which the lesson does not list\n"
    )


def test_a_lesson_that_lists_no_sources_fails(tmp_path, capsys):
    without = LESSON.replace("sources:\n  - title: Un libro de prueba\n", "")
    assert main([str(write(tmp_path, without))]) == 1
    assert capsys.readouterr().out == "broken prueba:\n  - the lesson lists no sources\n"


def test_several_lessons_fail_if_any_fails(tmp_path, capsys):
    good = write(tmp_path, LESSON, "buena")
    bad = write(tmp_path, "title: [sin cerrar\n", "mala")
    assert main([str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert out.startswith(f"ok buena ({good})\nbroken mala:\n  - not valid YAML")


def test_a_private_lesson_inside_the_repository_is_refused(capsys):
    inside = REPO_ROOT / "lessons" / "juez-en-dos-trazos.yaml"
    assert main(["--private", str(inside)]) == 1
    assert (
        "  - a private lesson must live outside the repository (ADR-0004); "
        "write it to the folder `tizzai-check --private-folder` prints\n"
    ) in capsys.readouterr().out


def test_a_private_lesson_outside_the_repository_passes(tmp_path):
    assert main(["--private", str(write(tmp_path, LESSON))]) == 0


def test_the_private_folder_is_printed_from_the_configuration(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "privadas"
    folder.mkdir()
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", str(folder))
    assert main(["--private-folder"]) == 0
    assert capsys.readouterr().out == f"{folder}\n"


def test_no_private_folder_configured_is_an_error(monkeypatch, capsys):
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", "")
    assert main(["--private-folder"]) == 1
    assert "TIZZAI_PRIVATE_LESSONS is not set" in capsys.readouterr().err


def test_a_private_folder_inside_the_repository_is_an_error(monkeypatch, capsys):
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", str(REPO_ROOT / "lessons"))
    assert main(["--private-folder"]) == 1
    assert "outside the repository" in capsys.readouterr().err


def test_the_command_is_installed_and_checks_the_repository_lessons():
    lessons = sorted(str(p) for p in (REPO_ROOT / "lessons").glob("*.yaml"))
    done = subprocess.run(
        ["uv", "run", "tizzai-check", *lessons], cwd=REPO_ROOT, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("ok ") == len(lessons)


def test_a_shape_no_sentence_names_fails_because_it_would_never_be_drawn(tmp_path, capsys):
    unnamed = LESSON.replace(
        "x: 100, y: 100}\n",
        "x: 100, y: 100}\n      - {id: juez, kind: ellipse, label: Juez, x: 400, y: 100}\n",
    )
    assert main([str(write(tmp_path, unnamed))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n  - shape 'juez' is never named, so the tutor never draws it\n"
    )


def test_straight_double_quotes_fail_because_they_break_the_tutors_steps(tmp_path, capsys):
    quoted = LESSON.replace("Empezamos por la respuesta.", 'Empezamos por la "respuesta".')
    assert main([str(write(tmp_path, quoted))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n  - segment 'respuesta' uses straight double quotes; write « » instead\n"
    )


def test_a_shape_of_another_way_its_script_never_names_fails(tmp_path, capsys):
    unnamed = LESSON.replace(
        "        - say: El modelo escribe la respuesta.\n          names: modelo\n",
        "        - say: El modelo escribe la respuesta.\n",
    )
    assert main([str(write(tmp_path, unnamed))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n  - shape 'modelo' is never named, so the tutor never draws it\n"
    )


def test_straight_double_quotes_in_another_way_fail(tmp_path, capsys):
    quoted = LESSON.replace("El modelo escribe la respuesta.", 'El "modelo" escribe la respuesta.')
    assert main([str(write(tmp_path, quoted))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n  - segment 'respuesta' uses straight double quotes; write « » instead\n"
    )


# Cited quotes (#12). A private lesson may cite, for each claim, a verbatim quote from a
# source file kept in the private lessons folder; `tizzai-check` finds every quote there.
# The source texts below are written for these tests.

SOURCE_TEXT = """\
Capítulo 3. Jueces

Un juez automático se compara con etiquetas humanas antes
de usarlo. Sin esa comparación, su tasa de aprobados no dice nada.
"""

CITED = LESSON.replace(
    "        names: respuesta\n",
    "        names: respuesta\n"
    "        cites:\n"
    "          - source: libro\n"
    "            quote: Un juez automático se compara con etiquetas humanas\n"
    "            where: capítulo 3\n",
).replace(
    "sources:\n  - title: Un libro de prueba\n",
    "sources:\n  - id: libro\n    title: Un libro de prueba\n    file: fuentes/libro.txt\n",
)


@pytest.fixture
def private(tmp_path, monkeypatch):
    """A private lessons folder outside the repository, holding one source file."""
    folder = tmp_path / "privadas"
    (folder / "fuentes").mkdir(parents=True)
    (folder / "fuentes" / "libro.txt").write_text(SOURCE_TEXT, encoding="utf-8")
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", str(folder))
    return folder


def test_a_quote_found_in_its_source_passes(private, capsys):
    assert main(["--private", str(write(private, CITED))]) == 0, capsys.readouterr().out


def test_a_quote_not_in_its_source_fails(private, capsys):
    wrong = CITED.replace("etiquetas humanas", "etiquetas de máquina")
    assert main(["--private", str(write(private, wrong))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - segment 'respuesta' quotes «Un juez automático se compara con etiquetas de máquina», "
        "which is not in source 'libro' (fuentes/libro.txt)\n"
    )


def test_a_source_file_that_is_missing_fails(private, capsys):
    (private / "fuentes" / "libro.txt").unlink()
    assert main(["--private", str(write(private, CITED))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - source 'libro' has no file fuentes/libro.txt in the private lessons folder\n"
    )


def test_a_cited_source_without_a_file_fails(private, capsys):
    fileless = CITED.replace("    file: fuentes/libro.txt\n", "")
    assert main(["--private", str(write(private, fileless))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n  - source 'libro' is quoted but has no file to check the quotes against\n"
    )


@pytest.mark.parametrize("outside", ["../libro.txt", "/etc/hostname"])
def test_a_source_file_outside_the_private_folder_fails(private, capsys, outside):
    elsewhere = CITED.replace("file: fuentes/libro.txt", f"file: {outside}")
    assert main(["--private", str(write(private, elsewhere))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        f"  - source 'libro' names file {outside}; source files must lie inside the private "
        "lessons folder (ADR-0004)\n"
    )


def test_a_source_file_that_leads_into_the_repository_fails(private, capsys):
    (private / "fuentes" / "libro.txt").unlink()
    (private / "fuentes" / "libro.txt").symlink_to(REPO_ROOT / "README.md")
    assert main(["--private", str(write(private, CITED))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - source 'libro' leads into the repository; source files must lie outside it "
        "(ADR-0004)\n"
    )


def test_quotes_cannot_be_checked_without_a_private_folder(private, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", "")
    assert main(["--private", str(write(tmp_path, CITED))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - the lesson quotes its sources, but TIZZAI_PRIVATE_LESSONS is not set, so the "
        "quotes cannot be checked\n"
    )


def test_a_lesson_in_the_repository_quotes_nothing(private, capsys):
    with tempfile.TemporaryDirectory(dir=REPO_ROOT) as folder:  # removed on exit, never committed
        assert main([str(write(Path(folder), CITED))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - a lesson in the repository quotes its sources; quotes belong only in private "
        "lessons, and public ones stay in our own words (ADR-0004)\n"
    )


def test_given_source_files_every_segment_cites_a_quote(private, capsys):
    second = CITED.replace(
        "sources:\n",
        "  - id: juez\n"
        "    idea: Un juez lee la respuesta.\n"
        "    shapes:\n"
        "      - {id: juez, kind: ellipse, label: Juez, x: 400, y: 100}\n"
        "    script:\n"
        "      - say: Un juez lee la respuesta.\n"
        "        names: juez\n"
        "    check_question: Con tus palabras, ¿qué hace el juez?\n"
        "    hints:\n"
        "      - Mira la elipse.\n"
        "    another_way:\n"
        "      shapes:\n"
        "        - {id: sello, kind: rectangle, label: Sello, x: 400, y: 400}\n"
        "      script:\n"
        "        - say: El juez pone un sello.\n"
        "          names: sello\n"
        "sources:\n",
    )
    assert main(["--private", str(write(private, second))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - segment 'juez' cites no quote, though the lesson's sources have files; "
        "back its claims with quotes\n"
    )


def test_a_quote_of_another_way_not_in_its_source_fails(private, capsys):
    cited = CITED.replace(
        "          names: modelo\n",
        "          names: modelo\n"
        "          cites:\n"
        "            - source: libro\n"
        "              quote: 'Sin esa comparación, su tasa de aprobados lo dice todo.'\n",
    )
    assert main(["--private", str(write(private, cited))]) == 1
    assert capsys.readouterr().out == (
        "broken prueba:\n"
        "  - segment 'respuesta' quotes «Sin esa comparación, su tasa de aprobados lo dice "
        "todo.», which is not in source 'libro' (fuentes/libro.txt)\n"
    )


def test_a_quote_of_another_way_found_in_its_source_passes(private, capsys):
    cited = CITED.replace(
        "          names: modelo\n",
        "          names: modelo\n"
        "          cites:\n"
        "            - source: libro\n"
        "              quote: 'Sin esa comparación, su tasa de aprobados no dice nada.'\n",
    )
    assert main(["--private", str(write(private, cited))]) == 0, capsys.readouterr().out
