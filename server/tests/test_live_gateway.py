"""The Live Session Protocol gateway, host journal/cuts/lease integration and pairing CLI."""

import base64
import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from tizzai.bot import lesson_routes
from tizzai.host import SessionHost, add_board_routes
from tizzai.lessons import LessonCatalog
from tizzai.live.gateway import add_live_routes
from tizzai.live.identity import IdentityError, IdentityStore
from tizzai.session import Session, SessionRefused
from tizzai.testing import FAKE_MODEL
from tizzai.trace import Trace, read_trace

PUBLIC = Path(__file__).parents[2] / "lessons"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_device_key():
    private_key = ec.generate_private_key(ec.SECP256R1())
    numbers = private_key.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "x": b64url(numbers.x.to_bytes(32, "big")),
        "y": b64url(numbers.y.to_bytes(32, "big")),
    }
    return private_key, jwk


def sign_raw(private_key: ec.EllipticCurvePrivateKey, message: bytes) -> str:
    der = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return b64url(raw)


def build_app(tmp_path, *, open_pairing=False, guard_offer=True, add_dummy_offer=False):
    catalog = LessonCatalog(PUBLIC, None)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or "juez-en-dos-trazos"),
            trace_dir=tmp_path / "sessions",
            model=FAKE_MODEL,
        )
    )
    identity = IdentityStore(tmp_path / "state")
    app = FastAPI()
    app.include_router(lesson_routes(catalog))
    add_board_routes(app, host)
    add_live_routes(app, host, identity, open_pairing=open_pairing, guard_offer=guard_offer)
    if add_dummy_offer:

        @app.post("/api/offer")
        async def dummy_offer() -> dict:
            return {"ok": True}

        @app.post("/sessions/{session_id}/api/offer")
        async def dummy_session_offer(session_id: str) -> dict:
            return {"ok": True, "session_id": session_id}

    return TestClient(app), host, identity


def device_headers(token: str) -> dict:
    return {"cookie": f"tizzai_device={token}"}


def pair(
    client: TestClient,
    identity: IdentityStore,
    *,
    capabilities: list[str] | None = None,
    name: str = "Laptop",
    open_pairing: bool = False,
):
    headers = {} if open_pairing else {"X-Tizzai-Owner": identity.owner_token}
    body = {"capabilities": capabilities} if capabilities is not None else {}
    response = client.post("/api/pair/code", headers=headers, json=body)
    assert response.status_code == 200, response.text
    pairing = response.json()
    private_key, jwk = new_device_key()
    claim = client.post(
        "/api/pair/claim",
        json={"token": pairing["token"], "name": name, "public_key_jwk": jwk},
    )
    assert claim.status_code == 200, claim.text
    token = client.cookies.get("tizzai_device")
    client.cookies.clear()
    assert token
    return private_key, jwk, claim.json(), token, pairing


def authenticate(ws, private_key: ec.EllipticCurvePrivateKey):
    challenge = ws.receive_json()
    assert challenge["type"] == "challenge"
    ws.send_json(
        {
            "type": "authenticate",
            "signature": sign_raw(private_key, challenge["nonce"].encode("utf-8")),
        }
    )
    attached = ws.receive_json()
    assert attached["type"] == "attached"
    snapshot = ws.receive_json()
    lease = ws.receive_json()
    lesson = ws.receive_json()
    return attached, snapshot, lease, lesson


def receive_until(ws, kind: str, limit: int = 20) -> list[dict]:
    messages = []
    for _ in range(limit):
        message = ws.receive_json()
        messages.append(message)
        if message.get("type") == kind:
            return messages
    raise AssertionError(f"did not receive {kind!r}; got {messages!r}")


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


class FakeRunner:
    def __init__(self) -> None:
        self.cancelled = False

    async def cancel(self) -> None:
        self.cancelled = True


def test_pairing_code_requires_owner_auth_unless_open(tmp_path, monkeypatch):
    client, _, identity = build_app(tmp_path)

    assert client.post("/api/pair/code", json={"capabilities": ["view"]}).status_code == 401
    assert (
        client.post("/api/pair/code", headers={"X-Tizzai-Owner": "wrong"}, json={}).status_code
        == 401
    )

    response = client.post(
        "/api/pair/code",
        headers={"X-Tizzai-Owner": identity.owner_token},
        json={"capabilities": ["view"], "ttl": 60},
    )
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"token", "code", "url_path", "expires_at", "capabilities"}
    assert data["url_path"] == f"/?pair={data['token']}"
    assert data["capabilities"] == ["view"]

    response = client.post(
        "/api/pair/code", headers={"Authorization": f"Bearer {identity.owner_token}"}
    )
    assert response.status_code == 200
    assert set(response.json()["capabilities"]) == {"view", "annotate", "control", "voice"}

    response = client.post(
        "/api/pair/code",
        headers={"X-Tizzai-Owner": identity.owner_token},
        json={"capabilities": ["admin"]},
    )
    assert response.status_code == 400
    assert "error" in response.json()

    monkeypatch.setenv("TIZZAI_PAIRING_OPEN", "yes")
    assert client.post("/api/pair/code").status_code == 200

    client_open, _, _ = build_app(tmp_path / "open", open_pairing=True)
    assert client_open.post("/api/pair/code").status_code == 200


@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_pairing_env_truthy_values_open_pairing(tmp_path, monkeypatch, value):
    client, _, _ = build_app(tmp_path)
    monkeypatch.setenv("TIZZAI_PAIRING_OPEN", value)
    assert client.post("/api/pair/code").status_code == 200


def test_claim_sets_cookie_and_me_works(tmp_path):
    client, _, identity = build_app(tmp_path)
    response = client.post(
        "/api/pair/code",
        headers={"X-Tizzai-Owner": identity.owner_token},
        json={"capabilities": ["view", "annotate"]},
    )
    pairing = response.json()
    private_key, jwk = new_device_key()
    claim = client.post(
        "/api/pair/claim",
        json={"token": pairing["token"], "name": "Laptop", "public_key_jwk": jwk},
    )
    assert claim.status_code == 200
    body = claim.json()
    assert set(body) == {"device_id", "name", "capabilities", "owner"}
    assert body["name"] == "Laptop"
    assert body["capabilities"] == ["view", "annotate"]
    assert body["owner"] == identity.owner_id
    assert body["device_id"].startswith("dev_")

    set_cookie = claim.headers["set-cookie"]
    assert "tizzai_device=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "samesite=lax" in set_cookie.lower()
    assert "Path=/" in set_cookie
    assert "Secure" not in set_cookie

    token = client.cookies.get("tizzai_device")
    client.cookies.clear()
    me = client.get("/api/me", headers=device_headers(token))
    assert me.status_code == 200
    assert me.json() == body

    _, other_jwk = new_device_key()
    again = client.post(
        "/api/pair/claim",
        json={"token": pairing["token"], "name": "Other", "public_key_jwk": other_jwk},
    )
    assert again.status_code in (400, 401, 422)
    assert "error" in again.json()

    assert client.get("/api/me").status_code == 401

    secure_claim = client.post(
        "/api/pair/claim",
        headers={"X-Forwarded-Proto": "https"},
        json={
            "token": client.post(
                "/api/pair/code",
                headers={"X-Tizzai-Owner": identity.owner_token},
            ).json()["token"],
            "name": "Phone",
            "public_key_jwk": new_device_key()[1],
        },
    )
    assert secure_claim.status_code == 200
    assert "Secure" in secure_claim.headers["set-cookie"]


def test_revoke_closes_an_open_live_socket(tmp_path):
    client, _, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)
    with client:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            authenticate(websocket, private_key)
            response = client.post(
                "/api/devices/revoke",
                headers={"X-Tizzai-Owner": identity.owner_token},
                json={"device_id": claimed["device_id"]},
            )
            assert response.status_code == 200
            with pytest.raises(WebSocketDisconnect) as closed:
                websocket.receive_json()
            assert closed.value.code == 4401


def test_host_connect_live_queues_snapshot_lease_and_lesson_on_the_live_wire(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)
    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        authenticate(websocket, private_key)
        websocket.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        receive_until(websocket, "start-result")

        live = host.connect_live("dev_live", ["view"])
        legacy = host.connect("dev_legacy")
        live_messages = [
            live.outbox.get_nowait(),
            live.outbox.get_nowait(),
            live.outbox.get_nowait(),
        ]
        legacy_messages = [
            legacy.outbox.get_nowait(),
            legacy.outbox.get_nowait(),
            legacy.outbox.get_nowait(),
        ]
        assert live.live is True and legacy.live is False
        assert live_messages[0] == host.current_session.board.snapshot()
        assert live_messages[1] == {
            "type": "voice-lease",
            "lease": {"holder": None, "epoch": 0, "state": "idle"},
        }
        assert live_messages[2] == {"type": "lesson", "lesson": "juez-en-dos-trazos"}
        assert legacy_messages[0] == host.current_session.board.snapshot()
        assert legacy_messages[1] == {"type": "voice-device", "device": None}
        assert legacy_messages[2] == {"type": "lesson", "lesson": "juez-en-dos-trazos"}
        host.disconnect_live(live)
        host.disconnect(legacy)

    events = read_trace(host.current_session.trace_path)
    assert [event["type"] for event in events].count("device_attached") == 2
    assert [event["type"] for event in events].count("device_detached") == 3


def test_revoke_requires_owner_auth_and_blocks_token_and_ws(tmp_path):
    client, _, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)

    assert (
        client.post("/api/devices/revoke", json={"device_id": claimed["device_id"]}).status_code
        == 401
    )
    missing = client.post(
        "/api/devices/revoke",
        headers={"X-Tizzai-Owner": identity.owner_token},
        json={"device_id": "dev_missing"},
    )
    assert missing.status_code == 404
    assert "error" in missing.json()

    revoked = client.post(
        "/api/devices/revoke",
        headers={"Authorization": f"Bearer {identity.owner_token}"},
        json={"device_id": claimed["device_id"]},
    )
    assert revoked.status_code == 200
    assert revoked.json() == {"revoked": True}
    assert client.get("/api/me", headers=device_headers(token)).status_code == 401

    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            websocket.receive_json()
    assert closed.value.code == 4401


def test_ws_auth_happy_path_attached_and_initial_state(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)

    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        attached, snapshot, lease, lesson = authenticate(websocket, private_key)

    assert set(attached) == {
        "type",
        "device",
        "owner",
        "capabilities",
        "session",
        "cursor",
        "clock",
        "voice_epoch",
    }
    assert attached["device"] == claimed["device_id"]
    assert attached["owner"] == identity.owner_id
    assert attached["capabilities"] == ["view", "annotate", "control", "voice"]
    assert attached["session"] is None
    assert attached["cursor"] == 0
    assert isinstance(attached["clock"], float)
    assert attached["voice_epoch"] == 0
    assert snapshot == {"type": "board-snapshot", "session": None, "seq": 0, "ops": []}
    assert lease == {"type": "voice-lease", "lease": {"holder": None, "epoch": 0, "state": "idle"}}
    assert lesson == {"type": "lesson", "lesson": None}


def test_ws_invalid_cookie_closes_4401(tmp_path):
    client, _, _ = build_app(tmp_path)
    for headers in ({}, {"cookie": "tizzai_device=not-a-token"}):
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/api/live", headers=headers) as websocket:
                websocket.receive_json()
        assert closed.value.code == 4401


def test_ws_invalid_signature_closes_4403(tmp_path):
    client, _, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)
    other_key, _ = new_device_key()

    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            challenge = websocket.receive_json()
            websocket.send_json(
                {
                    "type": "authenticate",
                    "signature": sign_raw(other_key, challenge["nonce"].encode("utf-8")),
                }
            )
            websocket.receive_json()
    assert closed.value.code == 4403


def test_view_only_capabilities_cannot_control_annotate_or_voice(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity, capabilities=["view"])

    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        attached, _, _, _ = authenticate(websocket, private_key)
        assert attached["capabilities"] == ["view"]

        websocket.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        error = websocket.receive_json()
        assert error["type"] == "start-result"
        assert error["ok"] is False
        assert error["request_id"] == "r1"
        assert "control" in error["error"]

        for kind in ("pause", "resume"):
            websocket.send_json({"type": kind})
            assert "control" in websocket.receive_json()["error"]

        websocket.send_json({"type": "annotate", "element": pencil_mark()})
        assert "annotate" in websocket.receive_json()["error"]
        websocket.send_json({"type": "erase", "id": "lapiz-1"})
        assert "annotate" in websocket.receive_json()["error"]
        websocket.send_json({"type": "release-voice"})
        assert "voice" in websocket.receive_json()["error"]
        websocket.send_json({"type": "mystery"})
        assert websocket.receive_json()["type"] == "error"

    assert host.current_session is None
    assert host.voice_lease.holder is None


def test_open_pairing_defaults_to_all_capabilities_and_starts_lessons(tmp_path):
    client, host, _ = build_app(tmp_path, open_pairing=True)
    private_key, _, _, token, pairing = pair(
        client, IdentityStore(tmp_path / "unused"), open_pairing=True
    )
    assert pairing["capabilities"] == ["view", "annotate", "control", "voice"]

    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        attached, _, _, _ = authenticate(websocket, private_key)
        assert attached["capabilities"] == ["view", "annotate", "control", "voice"]

        websocket.send_json(
            {"type": "start-lesson", "request_id": "req-1", "lesson": "juez-en-dos-trazos"}
        )
        messages = receive_until(websocket, "start-result")
        results = [m for m in messages if m["type"] == "start-result"]
        assert results == [
            {
                "type": "start-result",
                "request_id": "req-1",
                "ok": True,
                "lesson": "juez-en-dos-trazos",
            }
        ]
        assert any(
            m["type"] == "board-snapshot" and m["session"] == host.session.trace.session
            for m in messages
        )
        assert {"type": "lesson", "lesson": "juez-en-dos-trazos"} in messages

        websocket.send_json({"type": "annotate", "element": pencil_mark()})
        op = websocket.receive_json()
        assert op["type"] == "board-op"
        assert op["op"] == "annotation-added"
        assert "present_at" in op
        assert set(host.session.board.annotations) == {"lapiz-1"}

        websocket.send_json({"type": "erase", "id": "lapiz-1"})
        removed = websocket.receive_json()
        assert removed["op"] == "annotation-removed"
        assert set(host.session.board.annotations) == set()

        # Starting another lesson without confirmation reports it is running.
        websocket.send_json(
            {"type": "start-lesson", "request_id": "req-2", "lesson": "validar-un-juez"}
        )
        running = websocket.receive_json()
        assert running == {
            "type": "start-result",
            "request_id": "req-2",
            "ok": False,
            "running": "juez-en-dos-trazos",
        }
        # A broken or unknown lesson reports its problems.
        websocket.send_json(
            {
                "type": "start-lesson",
                "request_id": "req-3",
                "lesson": "no-existe",
                "confirm": True,
            }
        )
        problems = websocket.receive_json()
        assert problems["type"] == "start-result"
        assert problems["ok"] is False
        assert problems["request_id"] == "req-3"
        assert "problems" in problems


def test_clock_ping_pong_fields(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)

    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        authenticate(websocket, private_key)
        before = host.clock.now()
        websocket.send_json({"type": "clock-ping", "id": "p1", "t0": 12.5})
        pong = websocket.receive_json()
        after = host.clock.now()

    assert pong["type"] == "clock-pong"
    assert pong["id"] == "p1"
    assert pong["t0"] == 12.5
    assert before <= pong["t1"] <= pong["t2"] <= after


def test_attached_cursor_matches_trace_journal_and_reconnect_snapshot(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)

    with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
        attached, _, _, _ = authenticate(websocket, private_key)
        websocket.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        receive_until(websocket, "start-result")
        session = host.session
        websocket.send_json({"type": "annotate", "element": pencil_mark()})
        op = websocket.receive_json()
        assert "present_at" in op

        with client.websocket_connect("/api/live", headers=device_headers(token)) as second:
            attached2, snapshot2, lease2, lesson2 = authenticate(second, private_key)
            assert attached2["session"] == session.trace.session
            assert attached2["cursor"] == session.trace.cursor
            assert attached2["cursor"] == read_trace(session.trace_path)[-1]["seq"]
            assert snapshot2["session"] == session.trace.session
            assert snapshot2["seq"] == session.board.seq
            assert snapshot2["ops"] and all("present_at" not in item for item in snapshot2["ops"])
            assert lease2["type"] == "voice-lease"
            assert lesson2 == {"type": "lesson", "lesson": "juez-en-dos-trazos"}

    events = read_trace(session.trace_path)
    assert attached["cursor"] == 0
    assert all(event["session"] == session.trace.session for event in events)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    attached_events = [event for event in events if event["type"] == "device_attached"]
    assert [event["device"] for event in attached_events] == [claimed["device_id"]]
    detached_events = [event for event in events if event["type"] == "device_detached"]
    assert [event["device"] for event in detached_events] == [
        claimed["device_id"],
        claimed["device_id"],
    ]


def test_board_ops_present_at_cut_and_legacy_channel_unchanged(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)

    with (
        client,
        client.websocket_connect("/api/live", headers=device_headers(token)) as live_ws,
        client.websocket_connect("/api/board?device=laptop") as legacy,
    ):
        authenticate(live_ws, private_key)
        assert legacy.receive_json() == {
            "type": "board-snapshot",
            "session": None,
            "seq": 0,
            "ops": [],
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": None}
        assert legacy.receive_json() == {"type": "lesson", "lesson": None}

        live_ws.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        live_messages = receive_until(live_ws, "start-result")
        assert any(m["type"] == "start-result" for m in live_messages)
        legacy_messages = [legacy.receive_json() for _ in range(5)]
        assert legacy_messages[-2]["type"] == "board-snapshot"
        assert legacy_messages[-1] == {"type": "lesson", "lesson": "juez-en-dos-trazos"}
        session = host.session

        before = host.clock.now()
        live_ws.send_json({"type": "annotate", "element": pencil_mark()})
        live_op = live_ws.receive_json()
        after = host.clock.now()
        legacy_op = legacy.receive_json()
        assert live_op["type"] == "board-op"
        assert live_op["op"] == "annotation-added"
        assert "present_at" in live_op
        assert before <= live_op["present_at"] <= after + 0.25
        assert live_op["present_at"] == pytest.approx(before + 0.08, abs=0.15)
        assert "present_at" not in legacy_op
        assert legacy_op == {k: v for k, v in live_op.items() if k != "present_at"}

        live_ws.send_json({"type": "pause"})
        cut = live_ws.receive_json()
        legacy_freeze = legacy.receive_json()
        assert cut["type"] == "cut"
        assert set(cut) == {"type", "session", "seq", "reason", "at", "freeze"}
        assert cut["session"] == session.trace.session
        assert cut["reason"] == "pause"
        assert isinstance(cut["at"], float)
        assert cut["freeze"]["type"] == "board-op"
        assert cut["freeze"]["op"] == "freeze"
        assert cut["freeze"]["reason"] == "pause"
        assert cut["freeze"]["seq"] == cut["seq"]
        assert "present_at" not in cut["freeze"]
        assert legacy_freeze == cut["freeze"]

        cuts = [event for event in read_trace(session.trace_path) if event["type"] == "cut"]
        assert len(cuts) == 1
        assert cuts[0]["reason"] == "pause"
        assert cuts[0]["board_seq"] == cut["seq"]
        assert cuts[0]["at"] == cut["at"]

        live_ws.send_json({"type": "resume"})
        unfreeze_live = live_ws.receive_json()
        unfreeze_legacy = legacy.receive_json()
        assert unfreeze_live["op"] == "unfreeze"
        assert "present_at" in unfreeze_live
        assert "present_at" not in unfreeze_legacy
        assert unfreeze_legacy == {k: v for k, v in unfreeze_live.items() if k != "present_at"}


def test_voice_lease_broadcasts_fences_stale_release_and_drop_voice(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)

    with (
        client,
        client.websocket_connect("/api/live", headers=device_headers(token)) as live_ws,
        client.websocket_connect("/api/board?device=laptop") as legacy,
    ):
        authenticate(live_ws, private_key)
        [legacy.receive_json() for _ in range(3)]
        live_ws.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        receive_until(live_ws, "start-result")
        [legacy.receive_json() for _ in range(5)]

        first = FakeRunner()
        client.portal.call(host.take_voice, "dev_a", first)
        assert live_ws.receive_json() == {
            "type": "voice-lease",
            "lease": {"holder": "dev_a", "epoch": 1, "state": "active"},
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": "dev_a"}

        second = FakeRunner()
        client.portal.call(host.take_voice, "dev_b", second)
        assert first.cancelled is True
        assert live_ws.receive_json() == {
            "type": "voice-lease",
            "lease": {"holder": "dev_b", "epoch": 2, "state": "active"},
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": "dev_b"}

        # A stale runner release is fenced out: no broadcast, lease unchanged.
        host.release_voice(first)
        assert host.voice_lease.snapshot() == {
            "holder": "dev_b",
            "epoch": 2,
            "state": "active",
        }
        assert client.portal.call(host.drop_voice, "dev_a") is False
        assert host.voice_lease.holder == "dev_b"

        host.release_voice(second)
        assert live_ws.receive_json() == {
            "type": "voice-lease",
            "lease": {"holder": None, "epoch": 2, "state": "idle"},
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": None}

        host.release_voice(second)
        third = FakeRunner()
        client.portal.call(host.take_voice, "dev_c", third)
        assert live_ws.receive_json()["lease"] == {
            "holder": "dev_c",
            "epoch": 3,
            "state": "active",
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": "dev_c"}

        assert client.portal.call(host.drop_voice, "dev_c") is True
        assert third.cancelled is True
        assert live_ws.receive_json()["lease"] == {
            "holder": None,
            "epoch": 3,
            "state": "idle",
        }
        assert legacy.receive_json() == {"type": "voice-device", "device": None}

    leases = [
        event for event in read_trace(host.session.trace_path) if event["type"] == "voice_lease"
    ]
    assert [(event["holder"], event["epoch"], event["state"]) for event in leases] == [
        ("dev_a", 1, "active"),
        ("dev_b", 2, "active"),
        (None, 2, "idle"),
        ("dev_c", 3, "active"),
        (None, 3, "idle"),
    ]


def test_lesson_switch_releases_lease_and_broadcasts_on_live(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)

    with (
        client,
        client.websocket_connect("/api/live", headers=device_headers(token)) as live_ws,
    ):
        authenticate(live_ws, private_key)
        live_ws.send_json(
            {"type": "start-lesson", "request_id": "r1", "lesson": "juez-en-dos-trazos"}
        )
        receive_until(live_ws, "start-result")
        runner = FakeRunner()
        client.portal.call(host.take_voice, "dev_a", runner)
        assert live_ws.receive_json()["lease"]["holder"] == "dev_a"

        live_ws.send_json(
            {
                "type": "start-lesson",
                "request_id": "r2",
                "lesson": "validar-un-juez",
                "confirm": True,
            }
        )
        messages = [live_ws.receive_json() for _ in range(6)]
        assert messages[0] == {
            "type": "board-snapshot",
            "session": None,
            "seq": 0,
            "ops": [],
        }
        assert messages[1] == {
            "type": "voice-lease",
            "lease": {"holder": None, "epoch": 1, "state": "idle"},
        }
        assert messages[2] == {"type": "lesson", "lesson": None}
        assert messages[3]["type"] == "board-snapshot"
        assert messages[4] == {"type": "lesson", "lesson": "validar-un-juez"}
        assert messages[5] == {
            "type": "start-result",
            "request_id": "r2",
            "ok": True,
            "lesson": "validar-un-juez",
        }
        assert runner.cancelled is True
        assert host.voice_lease.holder is None


def test_offer_guard_checks_cookie_capability_and_session_id(tmp_path):
    client, _, identity = build_app(tmp_path, guard_offer=True, add_dummy_offer=True)

    response = client.post("/api/offer")
    assert response.status_code == 401
    assert response.json() == {"error": "pair this device first"}

    response = client.post("/api/offer", headers=device_headers("garbage"))
    assert response.status_code == 401
    assert "error" in response.json()

    _, _, _, view_token, _ = pair(client, identity, capabilities=["view"], name="Viewer")
    response = client.post("/api/offer", headers=device_headers(view_token))
    assert response.status_code == 403
    assert "error" in response.json()

    _, _, voice_device, voice_token, _ = pair(
        client, identity, capabilities=["voice"], name="Speaker"
    )
    response = client.post("/api/offer", headers=device_headers(voice_token))
    assert response.status_code == 403
    assert "session_id" in response.json()["error"]

    response = client.post("/api/offer?session_id=dev_other", headers=device_headers(voice_token))
    assert response.status_code == 403
    assert "error" in response.json()

    response = client.post(
        f"/api/offer?session_id={voice_device['device_id']}",
        headers=device_headers(voice_token),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    # Pipecat's unauthenticated /start and /sessions proxy cannot mint or reuse a voice.
    assert client.post("/start", json={"transport": "webrtc"}).status_code == 401
    for headers in ({}, device_headers(view_token), device_headers(voice_token)):
        response = client.post("/sessions/other/api/offer", headers=headers, json={})
        assert response.status_code in (401, 403)
    response = client.post(
        f"/sessions/{voice_device['device_id']}/api/offer",
        headers=device_headers(voice_token),
        json={},
    )
    assert response.status_code == 200
    assert response.json()["session_id"] == voice_device["device_id"]

    # Only POST /api/offer is guarded.
    assert client.get("/api/offer", headers=device_headers(voice_token)).status_code != 401


def test_offer_guard_can_be_disabled_and_routes_without_offer_still_work(tmp_path):
    client, _, identity = build_app(tmp_path, guard_offer=False, add_dummy_offer=True)
    assert client.post("/api/offer").status_code == 200

    client_no_offer, _, identity2 = build_app(tmp_path / "no-offer")
    assert (
        client_no_offer.post(
            "/api/pair/code", headers={"X-Tizzai-Owner": identity2.owner_token}
        ).status_code
        == 200
    )
    assert client_no_offer.post("/api/offer").status_code == 401


def test_trace_events_have_session_and_monotonic_seq_and_events_since(tmp_path):
    trace = Trace.create(tmp_path, "demo")
    first = trace.record("session_started", lesson="demo", model="fake")
    second = trace.record("board_op", op={"op": "fit-board"})
    third = trace.record("session_ended")
    session = trace.path.stem
    assert [event["seq"] for event in (first, second, third)] == [1, 2, 3]
    assert all(event["session"] == session for event in (first, second, third))
    assert first["lesson"] == "demo" and first["model"] == "fake"
    assert isinstance(first["t"], float)
    assert trace.cursor == 3
    assert trace.events_since(0) == [first, second, third]
    assert trace.events_since(1) == [second, third]
    assert trace.events_since(3) == []
    trace.close()
    assert read_trace(trace.path) == [first, second, third]


def test_refused_session_trace_also_has_session_and_seq(tmp_path):
    broken = tmp_path / "roto.yaml"
    broken.write_text("title: Roto\nlanguage: es\n", encoding="utf-8")
    with pytest.raises(SessionRefused):
        Session(broken, trace_dir=tmp_path / "sessions", model=FAKE_MODEL)
    [path] = (tmp_path / "sessions").glob("*.jsonl")
    events = read_trace(path)
    assert events[0]["type"] == "session_refused"
    assert events[0]["session"] == path.stem
    assert events[0]["seq"] == 1


def test_pair_cli_prints_url_and_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TIZZAI_STATE_DIR", str(tmp_path / "state"))
    from tizzai.live.pair import main

    assert main(["--capabilities", "view, voice", "--url-base", "https://example.test/"]) == 0
    out = capsys.readouterr().out
    match = re.search(r"Pairing URL: https://example\.test/\?pair=([A-Za-z0-9_-]+)", out)
    assert match
    assert re.search(r"Pairing code: [A-Z0-9]{10}", out)
    assert "Capabilities: view, voice" in out
    assert (tmp_path / "state" / "owner.json").exists()
    # A server process that never saw the CLI's memory still claims the printed token.
    server = IdentityStore(tmp_path / "state")
    _, jwk = new_device_key()
    claimed = server.claim_pairing(match.group(1), name="iPad", public_key_jwk=jwk)
    assert claimed["capabilities"] == ["view", "voice"]
    assert server.verify_token(claimed["token"]) is not None


def test_pairing_created_by_another_instance_claim_persists_and_codes_claim(tmp_path):
    state_dir = tmp_path / "state"
    server = IdentityStore(state_dir)
    cli = IdentityStore(state_dir)

    pairing = cli.create_pairing(capabilities=["view", "annotate"])
    _, jwk = new_device_key()
    claimed = server.claim_pairing(pairing["token"], name="iPad", public_key_jwk=jwk)
    assert claimed["capabilities"] == ["view", "annotate"]
    with pytest.raises(IdentityError):
        server.claim_pairing(pairing["token"], name="Again", public_key_jwk=jwk)

    by_code = cli.create_pairing(capabilities=["view"])
    _, phone_jwk = new_device_key()
    phone = server.claim_pairing(by_code["code"], name="Phone", public_key_jwk=phone_jwk)
    assert phone["capabilities"] == ["view"]
    reopened = IdentityStore(state_dir)
    assert reopened.verify_token(phone["token"]) is not None


def test_a_device_without_view_capability_cannot_attach(tmp_path):
    client, _, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity, capabilities=["annotate"])
    with client:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            with pytest.raises(WebSocketDisconnect) as closed:
                websocket.receive_json()
    assert closed.value.code == 4403


def test_revoke_drops_the_active_voice_lease_and_cancels_its_runner(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)
    device_id = claimed["device_id"]
    runner = FakeRunner()
    with client:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            authenticate(websocket, private_key)
            client.portal.call(host.take_voice, device_id, runner)
            messages = receive_until(websocket, "voice-lease")
            assert messages[-1]["lease"]["holder"] == device_id

            response = client.post(
                "/api/devices/revoke",
                headers={"X-Tizzai-Owner": identity.owner_token},
                json={"device_id": device_id},
            )
            assert response.status_code == 200
            assert runner.cancelled is True
            assert host.voice_lease.holder is None
            with pytest.raises(WebSocketDisconnect) as closed:
                websocket.receive_json()
            assert closed.value.code == 4401


def test_release_voice_releases_the_current_holder(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, claimed, token, _ = pair(client, identity)
    device_id = claimed["device_id"]
    runner = FakeRunner()
    with client:
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            authenticate(websocket, private_key)
            client.portal.call(host.take_voice, device_id, runner)
            assert receive_until(websocket, "voice-lease")[-1]["lease"]["holder"] == device_id
            websocket.send_json({"type": "release-voice"})
            assert receive_until(websocket, "voice-lease")[-1]["lease"]["holder"] is None
            assert runner.cancelled is True


def test_host_close_clears_the_session_and_late_disconnect_is_safe(tmp_path):
    client, host, identity = build_app(tmp_path)
    private_key, _, _, token, _ = pair(client, identity)
    with client:
        client.post("/api/session", json={"lesson": "juez-en-dos-trazos"})
        with client.websocket_connect("/api/live", headers=device_headers(token)) as websocket:
            authenticate(websocket, private_key)
            host.close()
            # Closing the link after the host has closed must not write to a closed trace.
            websocket.close()
    assert host.current_session is None
