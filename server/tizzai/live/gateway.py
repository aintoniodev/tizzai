"""The Live Session Protocol HTTP and WebSocket gateway (ADR-0006, docs/protocol.md)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
from collections.abc import Awaitable, Callable
from contextlib import suppress

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pipecat.runner.types import RunnerArguments, WebSocketRunnerArguments

from tizzai.host import LiveLink, SessionHost, SessionRunning
from tizzai.lesson import LessonError
from tizzai.live.identity import IdentityError, IdentityStore
from tizzai.session import SessionRefused

DEVICE_COOKIE = "tizzai_device"
AUTH_TIMEOUT_SECONDS = 5.0


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


def _parse(text: str) -> dict:
    try:
        message = json.loads(text)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


async def _json_object(
    request: Request, *, allow_empty: bool = False
) -> tuple[dict | None, JSONResponse | None]:
    raw = await request.body()
    if not raw or not raw.strip():
        if allow_empty:
            return {}, None
        return None, _json_error("request body must be a JSON object", 422)
    try:
        data = json.loads(raw)
    except ValueError:
        return None, _json_error("invalid JSON", 400)
    if not isinstance(data, dict):
        return None, _json_error("request body must be a JSON object", 400)
    return data, None


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _pairing_open(open_pairing: bool) -> bool:
    return bool(open_pairing) or _env_truthy("TIZZAI_PAIRING_OPEN")


def _owner_authorized(request: Request, identity: IdentityStore) -> bool:
    expected = identity.owner_token.encode("utf-8")
    provided: list[str] = []
    owner_header = request.headers.get("x-tizzai-owner")
    if owner_header is not None:
        provided.append(owner_header.strip())
    authorization = request.headers.get("authorization")
    if authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            provided.append(parts[1].strip())
    return any(secrets.compare_digest(token.encode("utf-8"), expected) for token in provided)


def _is_secure(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return any(part.strip().lower() == "https" for part in forwarded.split(","))


async def _safe_close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except Exception:
        pass


async def _send_outbox(websocket: WebSocket, link: LiveLink) -> None:
    try:
        while True:
            message = await link.outbox.get()
            await websocket.send_text(json.dumps(message, ensure_ascii=False))
    except asyncio.CancelledError:
        raise
    except Exception:
        return


async def _handle_message(
    message: dict,
    link: LiveLink,
    device: str,
    capabilities: list[str],
    host: SessionHost,
) -> None:
    kind = message.get("type")
    if kind == "clock-ping":
        t1 = host.clock.now()
        t2 = host.clock.now()
        link.send(
            {
                "type": "clock-pong",
                "id": message.get("id"),
                "t0": message.get("t0"),
                "t1": t1,
                "t2": t2,
            }
        )
        return
    if kind == "start-lesson":
        request_id = message.get("request_id")
        if "control" not in capabilities:
            link.send(
                {
                    "type": "start-result",
                    "request_id": request_id,
                    "ok": False,
                    "error": "capability control required",
                }
            )
            return
        lesson = message.get("lesson")
        if not isinstance(lesson, str):
            link.send({"type": "error", "error": "lesson is required"})
            return
        confirm = bool(message.get("confirm", False))
        try:
            session = await host.start_lesson(lesson, confirm=confirm)
        except SessionRunning as running:
            link.send(
                {
                    "type": "start-result",
                    "request_id": request_id,
                    "ok": False,
                    "running": running.running,
                }
            )
            return
        except (LessonError, SessionRefused) as error:
            link.send(
                {
                    "type": "start-result",
                    "request_id": request_id,
                    "ok": False,
                    "problems": error.problems,
                }
            )
            return
        link.send(
            {
                "type": "start-result",
                "request_id": request_id,
                "ok": True,
                "lesson": session.lesson.id,
            }
        )
        return
    if kind in ("pause", "resume"):
        if "control" not in capabilities:
            link.send({"type": "error", "error": "capability control required"})
            return
        await host.receive(device, message)
        return
    if kind in ("annotate", "erase"):
        if "annotate" not in capabilities:
            link.send({"type": "error", "error": "capability annotate required"})
            return
        await host.receive(device, message)
        return
    if kind == "release-voice":
        if "voice" not in capabilities:
            link.send({"type": "error", "error": "capability voice required"})
            return
        await host.drop_voice(device)
        return
    link.send({"type": "error", "error": f"unknown message type {kind!r}"})


def add_live_routes(
    app: FastAPI,
    host: SessionHost,
    identity: IdentityStore,
    *,
    open_pairing: bool = False,
    guard_offer: bool = True,
    voice: Callable[[RunnerArguments], Awaitable[None]] | None = None,
) -> None:
    """Install pairing, device, live WebSocket and the offer guard on ``app``.

    With ``voice`` (the runner's ``bot``), also the voice over a WebSocket at
    ``/api/voice`` (ADR-0007), for a paired device with the ``voice`` capability.
    """
    live_sockets: dict[str, set[WebSocket]] = {}

    @app.get("/api/live/health")
    async def live_health() -> dict:
        return {"ok": True}

    @app.post("/api/pair/code")
    async def pair_code(request: Request) -> JSONResponse:
        if not _pairing_open(open_pairing) and not _owner_authorized(request, identity):
            return _json_error("owner authentication required", 401)
        body, error = await _json_object(request, allow_empty=True)
        if error is not None:
            return error
        assert body is not None
        kwargs: dict = {}
        if body.get("capabilities") is not None:
            kwargs["capabilities"] = body["capabilities"]
        if body.get("ttl") is not None:
            kwargs["ttl"] = body["ttl"]
        try:
            pairing = identity.create_pairing(**kwargs)
        except IdentityError as exc:
            return _json_error(str(exc), 400)
        return JSONResponse(
            {
                "token": pairing["token"],
                "code": pairing["code"],
                "url_path": f"/?pair={pairing['token']}",
                "expires_at": pairing["expires_at"],
                "capabilities": pairing["capabilities"],
            }
        )

    @app.post("/api/pair/claim")
    async def pair_claim(request: Request) -> JSONResponse:
        body, error = await _json_object(request)
        if error is not None:
            return error
        assert body is not None
        token = body.get("token")
        name = body.get("name")
        public_key_jwk = body.get("public_key_jwk")
        if not isinstance(token, str) or not token:
            return _json_error("token is required", 422)
        if not isinstance(name, str):
            return _json_error("name is required", 422)
        if not isinstance(public_key_jwk, dict):
            return _json_error("public_key_jwk must be a JSON object", 422)
        try:
            claimed = identity.claim_pairing(token, name=name, public_key_jwk=public_key_jwk)
        except IdentityError as exc:
            return _json_error(str(exc), 400)
        claims = identity.verify_token(claimed.get("token")) or {}
        response = JSONResponse(
            {
                "device_id": claimed["device_id"],
                "name": claims.get("name", name),
                "capabilities": claimed["capabilities"],
                "owner": claimed["owner"],
            }
        )
        response.set_cookie(
            DEVICE_COOKIE,
            claimed["token"],
            httponly=True,
            samesite="lax",
            path="/",
            secure=_is_secure(request),
        )
        return response

    @app.get("/api/me")
    async def me(request: Request) -> JSONResponse:
        claims = identity.verify_token(request.cookies.get(DEVICE_COOKIE))
        if claims is None:
            return _json_error("not paired", 401)
        return JSONResponse(
            {
                "device_id": claims["device"],
                "name": claims.get("name"),
                "capabilities": claims.get("capabilities", []),
                "owner": claims.get("owner"),
            }
        )

    @app.post("/api/devices/revoke")
    async def revoke(request: Request) -> JSONResponse:
        if not _owner_authorized(request, identity):
            return _json_error("owner authentication required", 401)
        body, error = await _json_object(request)
        if error is not None:
            return error
        assert body is not None
        device_id = body.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            return _json_error("device_id is required", 422)
        if not identity.revoke(device_id):
            return _json_error("device not found", 404)
        # Revocation ends any live voice the device still held, even with its socket gone.
        await host.drop_voice(device_id)
        for websocket in list(live_sockets.get(device_id, ())):
            try:
                await websocket.close(code=4401)
            except Exception:
                pass
        return JSONResponse({"revoked": True})

    @app.websocket("/api/live")
    async def live(websocket: WebSocket) -> None:
        await websocket.accept()
        claims = identity.verify_token(websocket.cookies.get(DEVICE_COOKIE))
        if claims is None:
            await _safe_close(websocket, 4401)
            return
        if "view" not in claims.get("capabilities", []):
            await _safe_close(websocket, 4403)
            return
        nonce = _b64url(secrets.token_bytes(32))
        await websocket.send_text(json.dumps({"type": "challenge", "nonce": nonce}))
        try:
            text = await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
        except (WebSocketDisconnect, RuntimeError):
            return
        except TimeoutError:
            await _safe_close(websocket, 4408)
            return
        message = _parse(text)
        signature = message.get("signature") if message.get("type") == "authenticate" else None
        device = claims["device"]
        if not isinstance(signature, str) or not identity.verify_signature(
            device, nonce.encode("utf-8"), signature
        ):
            await _safe_close(websocket, 4403)
            return
        capabilities = list(claims.get("capabilities", []))
        link = host.connect_live(device, capabilities)
        live_sockets.setdefault(device, set()).add(websocket)
        session = host.current_session
        attached = {
            "type": "attached",
            "device": device,
            "owner": claims.get("owner"),
            "capabilities": capabilities,
            "session": session.trace.session if session is not None else None,
            "cursor": session.trace.cursor if session is not None else 0,
            "clock": host.clock.now(),
            "voice_epoch": host.voice_lease.epoch,
        }
        try:
            await websocket.send_text(json.dumps(attached, ensure_ascii=False))
        except Exception:
            live_sockets.get(device, set()).discard(websocket)
            host.disconnect_live(link)
            return
        sender = asyncio.create_task(_send_outbox(websocket, link))
        try:
            while True:
                try:
                    text = await websocket.receive_text()
                except (WebSocketDisconnect, RuntimeError):
                    break
                message = _parse(text)
                await _handle_message(message, link, device, capabilities, host)
        finally:
            sender.cancel()
            with suppress(asyncio.CancelledError):
                await sender
            live_sockets.get(device, set()).discard(websocket)
            if not live_sockets.get(device):
                live_sockets.pop(device, None)
            host.disconnect_live(link)

    if voice is not None:

        @app.websocket("/api/voice")
        async def voice_socket(websocket: WebSocket) -> None:
            # The same rules as /api/offer: a paired device with the voice capability,
            # and a session_id, if given, must name that device.
            await websocket.accept()
            claims = identity.verify_token(websocket.cookies.get(DEVICE_COOKIE))
            if claims is None:
                await _safe_close(websocket, 4401)
                return
            device = str(claims["device"])
            supplied = websocket.query_params.get("session_id")
            if "voice" not in claims.get("capabilities", []) or supplied not in (None, device):
                await _safe_close(websocket, 4403)
                return
            await voice(
                WebSocketRunnerArguments(
                    websocket=websocket, transport_type="websocket", session_id=device
                )
            )

    if guard_offer:

        def _voice_device_for(request: Request) -> str | None:
            claims = identity.verify_token(request.cookies.get(DEVICE_COOKIE))
            if claims is None:
                return None
            if "voice" not in (claims.get("capabilities") or []):
                return None
            return str(claims.get("device"))

        @app.middleware("http")
        async def guard_offer_middleware(request: Request, call_next):
            path = request.url.path
            method = request.method.upper()
            # Pipecat exposes /start and a /sessions proxy that can mint or reuse a
            # WebRTC pipeline without the paired device's identity. The live protocol
            # only offers directly on /api/offer with the paired device's session_id.
            if method == "POST" and path == "/start":
                return _json_error("use the paired live offer", 401)
            is_direct = path == "/api/offer" and method in ("POST", "PATCH")
            is_proxy = (
                method in ("POST", "PATCH")
                and path.startswith("/sessions/")
                and path.endswith("/api/offer")
            )
            if not is_direct and not is_proxy:
                return await call_next(request)
            device = _voice_device_for(request)
            if device is None:
                claims = identity.verify_token(request.cookies.get(DEVICE_COOKIE))
                if claims is None:
                    return _json_error("pair this device first", 401)
                return _json_error("voice capability required", 403)
            if is_proxy:
                # /sessions/<id>/api/offer: the id must name the paired device too.
                parts = path.split("/")
                supplied = parts[2] if len(parts) > 2 else ""
                if supplied != device:
                    return _json_error("session_id does not match paired device", 403)
            else:
                supplied = request.query_params.get("session_id")
                if supplied is None:
                    return _json_error("session_id is required", 403)
                if supplied != device:
                    return _json_error("session_id does not match paired device", 403)
            return await call_next(request)
