"""What the session server offers the board before a session: the lessons, and the choice of one."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tizzai.bot import chosen_lesson, lesson_routes
from tizzai.lessons import LessonCatalog

PUBLIC = Path(__file__).parents[2] / "lessons"


def test_the_board_gets_the_list_of_lessons_public_and_private(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    (private / "roto.yaml").write_text("title: Roto\nlanguage: es\n", encoding="utf-8")
    app = FastAPI()
    app.include_router(lesson_routes(LessonCatalog(PUBLIC, private)))

    response = TestClient(app).get("/api/lessons")

    assert response.status_code == 200
    lessons = {lesson["id"]: lesson for lesson in response.json()}
    assert lessons["juez-en-dos-trazos"] == {
        "id": "juez-en-dos-trazos",
        "title": "Un juez en dos trazos",
        "private": False,
        "problems": [],
    }
    assert lessons["roto"]["private"] is True
    assert "the lesson has no narrative thread" in lessons["roto"]["problems"]


def test_the_session_gives_the_lesson_the_device_chose():
    catalog = LessonCatalog(PUBLIC, None)
    assert chosen_lesson(catalog, {"lesson": "juez-en-dos-trazos"}, default="otra") == (
        PUBLIC / "juez-en-dos-trazos.yaml"
    )


def test_without_a_choice_the_session_gives_the_default_lesson():
    catalog = LessonCatalog(PUBLIC, None)
    assert chosen_lesson(catalog, None, default="juez-en-dos-trazos") == (
        PUBLIC / "juez-en-dos-trazos.yaml"
    )
