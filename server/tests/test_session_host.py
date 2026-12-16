"""The session server's front door: a device chooses the lesson, and every device sees its board.

These go through the server's real routes (FastAPI's test client), as the board does.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
import tizzai.host
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tizzai.bot import lesson_routes
from tizzai.host import SessionHost, add_board_routes, voice_bot
from tizzai.lesson import LessonError
from tizzai.lessons import LessonCatalog
from tizzai.session import Session, SessionRefused
from tizzai.testing import FAKE_MODEL
from tizzai.trace import read_trace

PUBLIC = Path(__file__).parents[2] / "lessons"


def server(tmp_path, private: Path | None = None) -> tuple[TestClient, SessionHost]:
    catalog = LessonCatalog(PUBLIC, private)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or "juez-en-dos-trazos"),
            trace_dir=tmp_path / "sessions",
            model=FAKE_MODEL,
        )
    )
    app = FastAPI()
    app.include_router(lesson_routes(catalog))
    add_board_routes(app, host)
    return TestClient(app), host


def test_the_session_gives_the_lesson_the_device_chose(tmp_path):
    client, host = server(tmp_path)

    response = client.post("/api/session", json={"lesson": "validar-un-juez"})

    assert response.status_code == 200
    assert host.session.lesson.id == "validar-un-juez"


def test_a_lesson_that_does_not_exist_is_refused_and_the_session_goes_on(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "validar-un-juez"})

    response = client.post("/api/session", json={"lesson": "no-existe", "confirm": True})

    assert response.status_code == 422
    assert response.json()["problems"] == ["there is no lesson 'no-existe'"]
    assert host.session.lesson.id == "validar-un-juez"


def test_a_broken_lesson_is_refused_with_its_problems(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    (private / "roto.yaml").write_text("title: Roto\nlanguage: es\n", encoding="utf-8")
    client, _ = server(tmp_path, private)

    response = client.post("/api/session", json={"lesson": "roto"})

    assert response.status_code == 422
    assert "the lesson has no narrative thread" in response.json()["problems"]


def test_a_lesson_naming_a_list_is_listed_broken_beside_the_good_ones(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    juez = (PUBLIC / "juez-en-dos-trazos.yaml").read_text(encoding="utf-8")
    odd = juez.replace("names: respuesta", "names: [respuesta]", 1)
    assert odd != juez
    (private / "raro.yaml").write_text(odd, encoding="utf-8")
    client, _ = server(tmp_path, private)

    response = client.get("/api/lessons")

    assert response.status_code == 200
    listed = {lesson["id"]: lesson["problems"] for lesson in response.json()}
    assert listed["juez-en-dos-trazos"] == []
    assert any("names shape ['respuesta']" in problem for problem in listed["raro"])


def test_choosing_the_lesson_already_given_keeps_the_session(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "validar-un-juez"})
    session = host.session
    session.go_to_segment(session.lesson.segments[1].id)

    client.post("/api/session", json={"lesson": "validar-un-juez"})

    assert host.session is session
    assert host.session.current_segment is session.lesson.segments[1]


def test_choosing_another_lesson_while_a_session_runs_is_refused_unless_confirmed(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    session = host.session
    session.board.add_shape(session.lesson.segments[0].shapes[0])

    with client.websocket_connect("/api/board?device=ipad") as ipad:
        assert ipad.receive_json()["seq"] == 1
        ipad.receive_json()  # who has the voice
        assert ipad.receive_json() == {"type": "lesson", "lesson": "juez-en-dos-trazos"}

        response = client.post("/api/session", json={"lesson": "validar-un-juez"})

        assert response.status_code == 409
        assert response.json() == {"running": "juez-en-dos-trazos"}
        # Nothing changed: the same session, and the iPad got nothing but its mark.
        assert host.session is session
        ipad.send_json({"type": "annotate", "element": pencil_mark()})
        assert ipad.receive_json()["op"] == "annotation-added"


class FakeVoice:
    """Stands in for a voice connection's runner: records that it was hung up."""

    def __init__(self) -> None:
        self.hung_up = False

    async def cancel(self) -> None:
        self.hung_up = True


class SlowVoice:
    """A voice connection that takes a moment to hang up, as a real pipeline does."""

    async def cancel(self) -> None:
        await asyncio.sleep(0.05)


@pytest.mark.parametrize("second", ["validar-un-juez", "juez-en-dos-trazos"])
async def test_a_lesson_started_while_another_switch_hangs_up_waits_for_it(tmp_path, second):
    _, host = server(tmp_path)
    await host.start_lesson("juez-en-dos-trazos")
    old = host.session
    await host.take_voice("laptop", SlowVoice())

    first, then = await asyncio.gather(
        host.start_lesson("validar-un-juez", confirm=True),
        host.start_lesson(second, confirm=True),
    )

    # Each start answers with the session it left running, and only the last one runs.
    assert first.lesson.id == "validar-un-juez"
    assert then is host.session
    assert then.lesson.id == second
    ended = [s for s in (old, first) if s is not then]
    for session in ended:
        assert [e["type"] for e in read_trace(session.trace_path)].count("session_ended") == 1
    traces = sorted((tmp_path / "sessions").glob("*.jsonl"))
    assert len(traces) == 1 + len({first, then})


class Joined(Exception):
    """Stops a voice connection once it has chosen its session."""


async def test_a_voice_that_connects_during_a_lesson_switch_joins_the_new_session(
    tmp_path, monkeypatch
):
    _, host = server(tmp_path)
    await host.start_lesson("juez-en-dos-trazos")

    async def create_transport(runner_args, params):
        # The learner confirms another lesson while the WebRTC connection is set up.
        await host.start_lesson("validar-un-juez", confirm=True)
        return object()

    monkeypatch.setattr(tizzai.host, "create_transport", create_transport)
    joined: list[Session] = []

    def speech_to_speech(session: Session):
        joined.append(session)
        raise Joined

    bot = voice_bot(host, speech_to_speech)
    with pytest.raises(Joined):
        await bot(SimpleNamespace(session_id="laptop", handle_sigint=False))

    assert joined == [host.session]
    assert joined[0].lesson.id == "validar-un-juez"


def test_a_confirmed_switch_ends_the_session_on_every_device_and_starts_the_new_one(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    old = host.session
    old.board.add_shape(old.lesson.segments[0].shapes[0])
    voice = FakeVoice()

    with (
        client,
        client.websocket_connect("/api/board?device=laptop") as laptop,
        client.websocket_connect("/api/board?device=ipad") as ipad,
    ):
        for device in (laptop, ipad):
            [device.receive_json() for _ in range(3)]  # board, voice, lesson
        client.portal.call(host.take_voice, "laptop", voice)
        for device in (laptop, ipad):
            assert device.receive_json() == {"type": "voice-device", "device": "laptop"}

        response = client.post("/api/session", json={"lesson": "validar-un-juez", "confirm": True})

        assert response.status_code == 200
        assert response.json() == {"lesson": "validar-un-juez"}
        for device in (laptop, ipad):
            assert [device.receive_json() for _ in range(5)] == [
                {"type": "board-snapshot", "session": None, "seq": 0, "ops": []},
                {"type": "voice-device", "device": None},
                {"type": "lesson", "lesson": None},
                host.session.board.snapshot(),
                {"type": "lesson", "lesson": "validar-un-juez"},
            ]
    assert voice.hung_up
    assert host.session.lesson.id == "validar-un-juez"
    assert read_trace(old.trace_path)[-1]["type"] == "session_ended"


def test_choosing_the_running_lesson_needs_no_confirmation(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "validar-un-juez"})

    response = client.post("/api/session", json={"lesson": "validar-un-juez"})

    assert response.status_code == 200


def test_with_no_session_running_a_lesson_starts_without_confirmation(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    with client:
        client.portal.call(host.end_session)
        response = client.post("/api/session", json={"lesson": "validar-un-juez"})

    assert response.status_code == 200
    assert host.session.lesson.id == "validar-un-juez"


def test_a_board_device_alone_sees_an_empty_board_and_starts_no_session(tmp_path):
    client, host = server(tmp_path)

    with client.websocket_connect("/api/board?device=ipad") as ipad:
        assert ipad.receive_json() == {
            "type": "board-snapshot",
            "session": None,
            "seq": 0,
            "ops": [],
        }
        assert ipad.receive_json() == {"type": "voice-device", "device": None}
        assert ipad.receive_json() == {"type": "lesson", "lesson": None}

    assert not list((tmp_path / "sessions").glob("*"))


def test_every_device_gets_each_new_operation_once_in_order_and_a_late_one_the_snapshot(
    tmp_path,
):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    board = host.session.board
    respuesta, juez = (s for segment in host.session.lesson.segments for s in segment.shapes)

    with (
        client.websocket_connect("/api/board?device=laptop") as laptop,
        client.websocket_connect("/api/board?device=ipad") as ipad,
    ):
        for device in (laptop, ipad):
            device.receive_json()  # the empty board
            device.receive_json()  # who has the voice
            device.receive_json()  # the lesson
        board.add_shape(respuesta)
        board.add_shape(juez)
        board.connect("respuesta", "juez", "lo evalúa")
        board.cross_out("respuesta")
        board.signal("juez", "underline")
        live = {
            name: [device.receive_json() for _ in range(5)]
            for name, device in (("laptop", laptop), ("ipad", ipad))
        }

        with client.websocket_connect("/api/board?device=tablet") as late:
            snapshot = late.receive_json()

    kinds = ["add-shape", "add-shape", "connect", "cross-out", "signal"]
    assert [op["op"] for op in live["laptop"]] == kinds
    assert [op["seq"] for op in live["laptop"]] == [1, 2, 3, 4, 5]
    assert live["ipad"] == live["laptop"]
    assert snapshot == {
        "type": "board-snapshot",
        "session": host.session.trace_path.stem,
        "seq": 5,
        "ops": live["laptop"],
    }
    assert {op["session"] for op in live["laptop"]} == {host.session.trace_path.stem}


def pencil_mark(mark_id: str = "lapiz-1") -> dict:
    return {
        "id": mark_id,
        "type": "freedraw",
        "x": 100,
        "y": 400,
        "width": 50,
        "height": 10,
        "points": [[0, 0], [25, 10], [50, 0]],
    }


def test_a_mark_drawn_on_one_device_reaches_every_device_and_late_ones_in_the_snapshot(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})

    with (
        client.websocket_connect("/api/board?device=laptop") as laptop,
        client.websocket_connect("/api/board?device=ipad") as ipad,
    ):
        for device in (laptop, ipad):
            device.receive_json()  # the empty board
            device.receive_json()  # who has the voice
            device.receive_json()  # the lesson

        ipad.send_json({"type": "annotate", "element": pencil_mark()})
        added = [device.receive_json() for device in (laptop, ipad)]
        ipad.send_json({"type": "annotate", "element": pencil_mark("lapiz-2")})
        ipad.send_json({"type": "erase", "id": "lapiz-1"})
        later = [laptop.receive_json(), laptop.receive_json()]

        with client.websocket_connect("/api/board?device=tablet") as late:
            snapshot = late.receive_json()

    assert added[0] == added[1]
    assert added[0]["op"] == "annotation-added"
    assert added[0]["seq"] == 1
    assert added[0]["element"]["customData"] == {"by": "learner"}
    assert [m["op"] for m in later] == ["annotation-added", "annotation-removed"]
    assert later[1]["id"] == "lapiz-1"
    assert [op["op"] for op in snapshot["ops"]] == [
        "annotation-added",
        "annotation-added",
        "annotation-removed",
    ]
    assert set(host.session.board.annotations) == {"lapiz-2"}


def test_a_mark_the_board_cannot_take_is_dropped_and_the_board_goes_on(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    host.session.board.add_shape(host.session.lesson.segments[0].shapes[0])

    with client.websocket_connect("/api/board?device=ipad") as ipad:
        ipad.receive_json()  # the board
        ipad.receive_json()  # who has the voice
        ipad.receive_json()  # the lesson
        ipad.send_json({"type": "annotate", "element": {**pencil_mark(), "id": "respuesta"}})
        ipad.send_json({"type": "annotate", "element": {**pencil_mark(), "type": "image"}})
        ipad.send_text("not json")
        ipad.send_json({"type": "erase", "id": "nada"})
        ipad.send_json({"type": "annotate", "element": pencil_mark()})

        assert ipad.receive_json()["seq"] == 2

    assert set(host.session.board.annotations) == {"lapiz-1"}


def test_a_mark_cannot_take_the_id_of_a_tutor_shape_or_arrow_not_drawn_yet(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    host.session.board.add_shape(host.session.lesson.segments[0].shapes[0])  # respuesta only

    with client.websocket_connect("/api/board?device=ipad") as ipad:
        [ipad.receive_json() for _ in range(3)]  # board, voice, lesson
        for taken in ("juez", "respuesta->juez"):
            ipad.send_json({"type": "annotate", "element": {**pencil_mark(), "id": taken}})
        ipad.send_json({"type": "annotate", "element": pencil_mark()})

        assert ipad.receive_json()["element"]["id"] == "lapiz-1"

    assert set(host.session.board.annotations) == {"lapiz-1"}


def test_a_mark_too_big_for_the_board_is_dropped_and_the_board_goes_on(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
    host.session.board.add_shape(host.session.lesson.segments[0].shapes[0])

    with client.websocket_connect("/api/board?device=ipad") as ipad:
        [ipad.receive_json() for _ in range(3)]  # board, voice, lesson
        far = {**pencil_mark("lejos"), "points": [[0, 0], [1e6, 0]]}
        wide = {**pencil_mark("ancho"), "type": "rectangle", "width": 1e6}
        away = {**pencil_mark("fuera"), "x": -1e6}
        for element in (far, wide, away):
            ipad.send_json({"type": "annotate", "element": element})
        ipad.send_json({"type": "annotate", "element": pencil_mark()})

        assert ipad.receive_json()["seq"] == 2

    assert set(host.session.board.annotations) == {"lapiz-1"}


def test_pause_or_resume_with_no_session_is_ignored_and_opens_no_lesson(tmp_path):
    catalog = LessonCatalog(PUBLIC, None)

    def new_session(lesson: str | None) -> Session:
        if lesson is None:
            raise LessonError("roto", ["the default lesson is broken"])
        return Session(catalog.path(lesson), trace_dir=tmp_path / "sessions", model=FAKE_MODEL)

    host = SessionHost(new_session)
    app = FastAPI()
    add_board_routes(app, host)
    client = TestClient(app)

    with client, client.websocket_connect("/api/board?device=ipad") as ipad:
        [ipad.receive_json() for _ in range(3)]  # board, voice, lesson
        ipad.send_json({"type": "pause"})
        ipad.send_json({"type": "resume"})
        client.post("/api/session", json={"lesson": "validar-un-juez"})

        # The board link lived on: it gets the new session's board and lesson.
        received = [ipad.receive_json() for _ in range(5)]
        assert received[-2] == host.session.board.snapshot()
        assert received[-1] == {"type": "lesson", "lesson": "validar-un-juez"}


def test_any_device_can_pause_and_resume_the_lesson_with_its_button(tmp_path):
    client, host = server(tmp_path)
    client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})

    # One event loop for both devices, as on the real server: a device's message
    # wakes the other device's sender.
    with (
        client,
        client.websocket_connect("/api/board?device=laptop") as laptop,
        client.websocket_connect("/api/board?device=ipad") as ipad,
    ):
        for device in (laptop, ipad):
            device.receive_json()  # the empty board
            device.receive_json()  # who has the voice
            device.receive_json()  # the lesson
        ipad.send_json({"type": "pause"})
        paused = laptop.receive_json()
        assert ipad.receive_json() == paused
        laptop.send_json({"type": "resume"})
        resumed = ipad.receive_json()

    assert (paused["op"], paused["reason"]) == ("freeze", "pause")
    assert resumed["op"] == "unfreeze"
    assert not host.session.paused


# A private lesson that cites its source (#12). The source text is written for these tests.
CITED_LESSON = """\
title: Una lección citada
language: es
thread: Primero vemos la respuesta.
segments:
  - id: respuesta
    idea: El modelo da una respuesta.
    shapes:
      - {id: respuesta, kind: rectangle, label: Respuesta, x: 100, y: 100}
    script:
      - say: Empezamos por la respuesta.
        names: respuesta
        cites:
          - {source: libro, quote: Toda respuesta sale del modelo, where: capítulo 1}
    check_question: Con tus palabras, ¿de dónde sale la respuesta?
    hints:
      - Mira el rectángulo.
    another_way:
      shapes:
        - {id: modelo, kind: diamond, label: Modelo, x: 100, y: 400}
      script:
        - say: El modelo escribe la respuesta.
          names: modelo
          cites:
            - {source: libro, quote: El modelo escribe cada respuesta, where: capítulo 2}
sources:
  - {id: libro, title: Un libro de prueba, file: fuentes/libro.txt}
"""
SOURCE_TEXT = """\
Capítulo 1. Toda respuesta sale del modelo, palabra a palabra.
Capítulo 2. El modelo escribe cada respuesta.
"""


def private_lesson(
    tmp_path, monkeypatch, lesson: str = CITED_LESSON, source: str | None = SOURCE_TEXT
):
    """A private lessons folder outside the repository, with one cited lesson and its source."""
    private = tmp_path / "privadas"
    (private / "fuentes").mkdir(parents=True)
    (private / "citada.yaml").write_text(lesson, encoding="utf-8")
    if source is not None:
        (private / "fuentes" / "libro.txt").write_text(source, encoding="utf-8")
    monkeypatch.setenv("TIZZAI_PRIVATE_LESSONS", str(private))
    return private


def test_a_lesson_whose_quotes_are_in_its_source_starts(tmp_path, monkeypatch):
    client, host = server(tmp_path, private_lesson(tmp_path, monkeypatch))

    with client:
        response = client.post("/api/session", json={"lesson": "citada"})

    assert response.status_code == 200
    assert host.session.lesson.id == "citada"


def test_a_lesson_whose_quote_is_not_in_its_source_is_refused_and_the_session_goes_on(
    tmp_path, monkeypatch
):
    broken = CITED_LESSON.replace("El modelo escribe cada respuesta", "El modelo inventa")
    client, host = server(tmp_path, private_lesson(tmp_path, monkeypatch, broken))

    with client:
        client.post("/api/session", json={"lesson": "validar-un-juez"})
        # Even a confirmed switch is refused before the running session ends.
        response = client.post("/api/session", json={"lesson": "citada", "confirm": True})

    assert response.status_code == 422
    assert response.json()["problems"] == [
        "segment 'respuesta' quotes «El modelo inventa», which is not in source 'libro' "
        "(fuentes/libro.txt)"
    ]
    assert host.session.lesson.id == "validar-un-juez"


def test_a_lesson_whose_source_file_is_missing_is_refused(tmp_path, monkeypatch):
    """As tizzai-check does: a quote that cannot be checked is not taken as found."""
    client, _ = server(tmp_path, private_lesson(tmp_path, monkeypatch, source=None))

    with client:
        response = client.post("/api/session", json={"lesson": "citada"})

    assert response.status_code == 422
    assert response.json()["problems"] == [
        "source 'libro' has no file fuentes/libro.txt in the private lessons folder"
    ]


def test_the_default_lesson_with_a_broken_quote_is_refused(tmp_path, monkeypatch):
    """The lesson TIZZAI_LESSON names is refused the same way when no device chose one."""
    broken = CITED_LESSON.replace("Toda respuesta sale del modelo", "Ninguna respuesta")
    private = private_lesson(tmp_path, monkeypatch, broken)
    catalog = LessonCatalog(PUBLIC, private)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or "citada"), trace_dir=tmp_path / "sessions", model=FAKE_MODEL
        )
    )

    with pytest.raises(SessionRefused) as refused:
        _ = host.session

    assert refused.value.problems == [
        "segment 'respuesta' quotes «Ninguna respuesta», which is not in source 'libro' "
        "(fuentes/libro.txt)"
    ]
