"""The picker lists a lesson whose cited quote is broken as one that cannot be given.

These go through the server's real route (FastAPI's test client), as the board does.
Starting such a lesson is refused too (test_session_host.py).
"""

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tizzai.bot import lesson_routes
from tizzai.lessons import LessonCatalog

PUBLIC = Path(__file__).parents[2] / "lessons"
CITED_LESSON = """\
title: Una lección citada
language: es
thread: Una idea, citada de un libro.
segments:
  - id: respuesta
    idea: El modelo escribe la respuesta.
    shapes:
      - {id: modelo, kind: rectangle, label: Modelo, x: 100, y: 100}
    script:
      - say: El modelo escribe la respuesta.
        names: modelo
        cites:
          - {source: libro, quote: El modelo escribe cada respuesta, where: capítulo 1}
    check_question: ¿Quién escribe la respuesta?
    hints:
      - Mira el rectángulo.
    another_way:
      shapes:
        - {id: modelo2, kind: rectangle, label: Modelo, x: 100, y: 300}
      script:
        - say: El modelo escribe la respuesta.
          names: modelo2
sources:
  - {id: libro, title: Un libro de prueba, file: fuentes/libro.txt}
"""
BROKEN = "segment 'respuesta' quotes «El modelo escribe cada respuesta», which is not in "
BROKEN += "source 'libro' (fuentes/libro.txt)"


def lessons_server(tmp_path, monkeypatch) -> tuple[TestClient, Path]:
    """The lesson list, with a private folder outside the repository holding one cited lesson."""
    private = tmp_path / "privadas"
    (private / "fuentes").mkdir(parents=True)
    (private / "citada.yaml").write_text(CITED_LESSON, encoding="utf-8")
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", str(private))
    app = FastAPI()
    app.include_router(lesson_routes(LessonCatalog(PUBLIC, private)))
    return TestClient(app), private


def listed(client: TestClient) -> dict:
    return {lesson["id"]: lesson for lesson in client.get("/api/lessons").json()}


def test_a_lesson_whose_quote_is_not_in_its_source_is_listed_as_broken_until_fixed(
    tmp_path, monkeypatch
):
    client, private = lessons_server(tmp_path, monkeypatch)
    source = private / "fuentes" / "libro.txt"
    source.write_text("Capítulo 1. El modelo inventa la respuesta.\n", encoding="utf-8")

    assert listed(client)["citada"]["problems"] == [BROKEN]

    source.write_text("Capítulo 1. El modelo escribe cada respuesta.\n", encoding="utf-8")

    assert listed(client)["citada"]["problems"] == []


def test_a_lesson_whose_source_file_is_missing_is_listed_as_broken_until_it_is_copied(
    tmp_path, monkeypatch
):
    """A private source not copied to this machine is broken the same way."""
    client, private = lessons_server(tmp_path, monkeypatch)

    assert listed(client)["citada"]["problems"] == [
        "source 'libro' has no file fuentes/libro.txt in the private lessons folder"
    ]

    (private / "fuentes" / "libro.txt").write_text(
        "Capítulo 1. El modelo escribe cada respuesta.\n", encoding="utf-8"
    )

    assert listed(client)["citada"]["problems"] == []


def test_an_edited_lesson_is_checked_again(tmp_path, monkeypatch):
    client, private = lessons_server(tmp_path, monkeypatch)
    (private / "fuentes" / "libro.txt").write_text(
        "Capítulo 1. El modelo escribe cada respuesta.\n", encoding="utf-8"
    )
    assert listed(client)["citada"]["problems"] == []

    lesson = private / "citada.yaml"
    lesson.write_text(CITED_LESSON.replace("escribe cada", "inventa cada"), encoding="utf-8")
    stat = lesson.stat()  # an editor may keep the size; the time still moves on
    os.utime(lesson, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    assert listed(client)["citada"]["problems"] == [BROKEN.replace("escribe cada", "inventa cada")]
