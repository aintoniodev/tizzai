"""The lesson catalog: public lessons from the repository and private ones from outside it (ADR-0004)."""

import shutil
from pathlib import Path

import pytest
from tizzai.lesson import LessonError
from tizzai.lessons import LessonCatalog

PUBLIC = Path(__file__).parents[2] / "lessons"
JUEZ = PUBLIC / "juez-en-dos-trazos.yaml"


def private_folder(tmp_path, **lessons):
    folder = tmp_path / "private"
    folder.mkdir()
    for name, text in lessons.items():
        (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    return folder


def juez_titled(title):
    return JUEZ.read_text(encoding="utf-8").replace(
        "title: Un juez en dos trazos", f"title: {title}"
    )


def test_the_catalog_lists_public_and_private_lessons_together(tmp_path):
    private = private_folder(tmp_path, **{"juez-con-datos-reales": juez_titled("Un juez privado")})

    catalog = LessonCatalog(PUBLIC, private)

    listed = {entry.id: entry for entry in catalog.entries()}
    assert listed["juez-en-dos-trazos"].title == "Un juez en dos trazos"
    assert listed["juez-en-dos-trazos"].private is False
    assert listed["juez-con-datos-reales"].title == "Un juez privado"
    assert listed["juez-con-datos-reales"].private is True
    assert catalog.path("juez-con-datos-reales") == private / "juez-con-datos-reales.yaml"


def test_without_a_private_folder_the_catalog_lists_public_lessons_only(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    shutil.copy(JUEZ, public)

    entries = LessonCatalog(public, None).entries()

    assert [(e.id, e.private, e.problems) for e in entries] == [("juez-en-dos-trazos", False, [])]


def test_a_broken_lesson_is_listed_with_its_problems(tmp_path):
    private = private_folder(tmp_path, roto="title: Roto\nlanguage: xx\n")

    [roto] = [e for e in LessonCatalog(PUBLIC, private).entries() if e.id == "roto"]

    assert roto.title == "Roto"
    assert "unknown language 'xx'; use one of: es, en" in roto.problems


def test_a_private_lesson_cannot_take_the_id_of_a_public_one(tmp_path):
    private = private_folder(tmp_path, **{"juez-en-dos-trazos": juez_titled("Impostor")})

    entries = [e for e in LessonCatalog(PUBLIC, private).entries() if e.id == "juez-en-dos-trazos"]

    assert [(e.title, e.private, e.problems) for e in entries] == [
        ("Un juez en dos trazos", False, []),
        ("Impostor", True, ["a public lesson already has the id 'juez-en-dos-trazos'"]),
    ]
    assert LessonCatalog(PUBLIC, private).path("juez-en-dos-trazos") == JUEZ


def test_asking_for_a_lesson_that_does_not_exist_is_an_error(tmp_path):
    with pytest.raises(LessonError, match="no lesson"):
        LessonCatalog(PUBLIC, None).path("no-existe")


def test_a_lesson_id_cannot_reach_outside_the_lesson_folders(tmp_path):
    with pytest.raises(LessonError, match="no lesson"):
        LessonCatalog(PUBLIC, None).path("../pyproject")
