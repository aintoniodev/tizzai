"""What the session server offers the board before a session: the lessons.

The choice of a lesson is in test_session_host.py.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tizzai.bot import lesson_routes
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
