"""The voice over a WebSocket (ADR-0007): /api/voice, under the same rules as /api/offer."""

import asyncio
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipecat.frames.frames import (
    InputAudioRawFrame,
    InputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
)
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from starlette.websockets import WebSocketDisconnect
from test_live_gateway import authenticate, device_headers, pair, receive_until
from tizzai.host import SessionHost, voice_bot
from tizzai.lessons import LessonCatalog
from tizzai.live.gateway import add_live_routes
from tizzai.live.identity import IdentityStore
from tizzai.session import Session
from tizzai.testing import FAKE_MODEL, FakeTutor, draw, say

FAKE_LESSONS = Path(__file__).parents[2] / "web" / "tests" / "fake" / "lessons"


def build_app(tmp_path):
    catalog = LessonCatalog(FAKE_LESSONS, None)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or "tres-formas"),
            trace_dir=tmp_path / "sessions",
            model=FAKE_MODEL,
        )
    )
    identity = IdentityStore(tmp_path / "state")
    bot = voice_bot(
        host,
        lambda session: FakeTutor(replies=[[draw("a"), say("Esta es A.", 0.2)]]),
    )
    app = FastAPI()
    add_live_routes(app, host, identity, voice=bot)
    return TestClient(app), host, identity


SERIALIZER = ProtobufFrameSerializer()


def client_ready() -> bytes:
    """What Pipecat's client sends once it listens: RTVI's client-ready, as protobuf."""
    message = {
        "label": "rtvi-ai",
        "type": "client-ready",
        "id": "ready-1",
        "data": {"version": "1.2.0", "about": {"library": "test"}},
    }
    return asyncio.run(SERIALIZER.serialize(OutputTransportMessageUrgentFrame(message=message)))


def hear(ws, *, limit: int = 400):
    """Read the voice socket until the tutor's audio and a board operation have come."""
    audio = 0
    ops: list[dict] = []
    for _ in range(limit):
        frame = asyncio.run(SERIALIZER.deserialize(ws.receive_bytes()))
        if isinstance(frame, InputAudioRawFrame):
            audio += len(frame.audio)
            assert frame.sample_rate == 24000
        elif isinstance(frame, InputTransportMessageFrame):
            data = frame.message.get("data") or {}
            if frame.message.get("type") == "server-message" and data.get("type") == "board-op":
                ops.append(data)
        if audio and ops:
            return audio, ops
    raise AssertionError(f"no audio and board op: audio={audio} ops={ops}")


def test_a_paired_device_with_voice_hears_the_tutor_and_gets_its_board_ops(tmp_path):
    client, host, identity = build_app(tmp_path)
    _, _, claimed, token, _ = pair(client, identity)
    with client:
        with client.websocket_connect("/api/voice", headers=device_headers(token)) as voice:
            voice.send_bytes(client_ready())
            audio, ops = hear(voice)
            assert audio > 0
            assert ops[0]["op"] == "add-shape" and ops[0]["shape"]["id"] == "a"
            assert host.voice_lease.holder == claimed["device_id"]


def test_a_device_without_voice_cannot_open_the_voice_socket(tmp_path):
    client, host, identity = build_app(tmp_path)
    _, _, _, token, _ = pair(client, identity, capabilities=["view", "annotate"])
    with client:
        with client.websocket_connect("/api/voice", headers=device_headers(token)) as voice:
            with pytest.raises(WebSocketDisconnect) as closed:
                voice.receive_bytes()
    assert closed.value.code == 4403
    assert host.voice_lease.holder is None


def test_an_unpaired_device_cannot_open_the_voice_socket(tmp_path):
    client, host, _ = build_app(tmp_path)
    with client:
        with client.websocket_connect("/api/voice") as voice:
            with pytest.raises(WebSocketDisconnect) as closed:
                voice.receive_bytes()
    assert closed.value.code == 4401
    assert host.voice_lease.holder is None


def hung_up(ws, *, timeout: float = 10.0) -> bool:
    """Whether the server closes the voice socket within ``timeout`` seconds.

    What it still had queued is read first. The reading runs in a daemon thread,
    since the test client's receive has no timeout of its own.
    """
    closed = threading.Event()

    def read() -> None:
        try:
            while True:
                ws.receive_bytes()
        except WebSocketDisconnect:
            closed.set()

    threading.Thread(target=read, daemon=True).start()
    return closed.wait(timeout)


def test_a_lesson_switch_hangs_up_the_websocket_voice(tmp_path):
    client, host, identity = build_app(tmp_path)
    pair_result = pair(client, identity)
    token = pair_result[3]
    with client:
        with client.websocket_connect("/api/voice", headers=device_headers(token)) as voice:
            voice.send_bytes(client_ready())
            hear(voice)
            client.portal.call(lambda: host.start_lesson("una-forma", confirm=True))
            assert hung_up(voice)
    assert host.voice_lease.holder is None


def test_revoking_the_device_hangs_up_its_websocket_voice(tmp_path):
    client, host, identity = build_app(tmp_path)
    _, _, claimed, token, _ = pair(client, identity)
    with client:
        with client.websocket_connect("/api/voice", headers=device_headers(token)) as voice:
            voice.send_bytes(client_ready())
            hear(voice)
            response = client.post(
                "/api/devices/revoke",
                headers={"X-Tizzai-Owner": identity.owner_token},
                json={"device_id": claimed["device_id"]},
            )
            assert response.status_code == 200
            assert hung_up(voice)
    assert host.voice_lease.holder is None


def test_the_voice_moves_to_the_device_that_opens_it_last_and_the_journal_says_so(tmp_path):
    client, host, identity = build_app(tmp_path)
    laptop_key, _, laptop, laptop_token, _ = pair(client, identity, name="Laptop")
    _, _, phone, phone_token, _ = pair(client, identity, name="Phone")
    with client:
        with client.websocket_connect("/api/live", headers=device_headers(laptop_token)) as live:
            authenticate(live, laptop_key)
            with client.websocket_connect(
                "/api/voice", headers=device_headers(laptop_token)
            ) as first:
                first.send_bytes(client_ready())
                hear(first)
                assert (
                    receive_until(live, "voice-lease")[-1]["lease"]["holder"]
                    == (laptop["device_id"])
                )
                with client.websocket_connect(
                    "/api/voice", headers=device_headers(phone_token)
                ) as second:
                    assert hung_up(first)
                    lease = receive_until(live, "voice-lease")[-1]["lease"]
                    assert lease["holder"] == phone["device_id"]
                    assert lease["epoch"] == 2
                    second.close()
        trace = host.session.trace
        holders = [e["holder"] for e in trace.events_since(0) if e["type"] == "voice_lease"]
    assert holders[:2] == [laptop["device_id"], phone["device_id"]]


def test_a_session_id_naming_another_device_is_refused(tmp_path):
    client, host, identity = build_app(tmp_path)
    _, _, _, token, _ = pair(client, identity)
    with client:
        with client.websocket_connect(
            "/api/voice?session_id=dev_someone-else", headers=device_headers(token)
        ) as voice:
            with pytest.raises(WebSocketDisconnect) as closed:
                voice.receive_bytes()
    assert closed.value.code == 4403
