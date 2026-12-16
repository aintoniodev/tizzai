# Live Session Protocol v0 — wire and module contract

This is the implementation contract for ADR-0006. Code names and wire fields here are binding across modules and tests; follow-up work extends them rather than renaming them.

## Vocabulary

- **Owner**: the learner's long-lived identity. `owner_id` is `own_<b64url(sha256(canonical public JWK))[:16]>` (prefix length may be longer; tests treat it as opaque).
- **Device**: an enrolled browser/device with a P-256 keypair and a capability set. `device_id` is `dev_<b64url(sha256(canonical public JWK))>` or equivalent stable id; tests treat it as opaque.
- **Capabilities**: subset of `("view", "annotate", "control", "voice")`. Default for a new pairing: all four.
- **Protocol clock**: host-wide monotonic seconds since process start (`SessionClock.now()`). Not the session trace's `t` (which starts at session creation).
- **Board seq**: per-session board operation sequence (existing `Board.seq`).
- **Journal seq**: per-session trace/journal event sequence, starting at 1. Cursor = last journal seq seen.

## Signatures and keys

- Keys are ECDSA P-256 (`namedCurve: "P-256"`).
- WebCrypto `sign`/`verify` returns/accepts raw 64-byte `r || s`, encoded as base64url without padding. Server verifies/creates with `cryptography` `ec.ECDSA(hashes.SHA256())`, converting raw <-> DER with `encode_dss_signature`/`decode_dss_signature`.
- Device private keys live in IndexedDB as non-extractable `CryptoKey`s. Public keys are JWK (`kty: "EC", crv: "P-256", x, y`).
- Owner token/capability token format: `base64url(JSON payload) + "." + base64url(ES256 signature by owner key)`. Payload: `{"v": 1, "owner": owner_id, "device": device_id, "name": str, "public_key_jwk": {...}, "capabilities": [...], "iat": int, "exp": int}`. Expiry is long-lived (default 30 days; tests can pass a ttl). The owner public key verifies it; the server also checks the device record is active.

## Identity persistence and API (`server/tizzai/live/identity.py`)

State dir comes from `TIZZAI_STATE_DIR` or defaults to `Path.home() / ".tizzai"`. Create it mode 0700; key files 0600. Files: `owner.json` (owner private/public JWK + owner_id), `devices.json` (device records, including a `generation` that advances on every (re)pair and revocation so old tokens cannot survive), `owner_token` (random urlsafe admin token; env `TIZZAI_OWNER_TOKEN` overrides). One-time pairing records are persisted under `pairings/` (0600, claimed by atomic rename) so `tizzai-pair` in one process can be claimed by a running server process. They expire after 300 s by default; the short display code is 10 base32 characters and maps to the same record, while the URL token is 256 bits.

```python
CAPABILITIES = ("view", "annotate", "control", "voice")


@dataclass
class DeviceRecord:
    id: str
    name: str
    public_key_jwk: dict
    capabilities: list[str]
    active: bool
    created_at: float


class IdentityStore:
    def __init__(self, state_dir: Path, *, owner_token: str | None = None) -> None: ...
    @property
    def owner_id(self) -> str: ...
    @property
    def owner_token(self) -> str: ...
    @property
    def owner_public_jwk(self) -> dict: ...

    def create_pairing(
        self, *, capabilities: Sequence[str] | None = None, ttl: float = 300
    ) -> dict:
        """Return {"token", "code", "expires_at", "capabilities"}. Token is a random URL-safe secret; code is a short display form (tests may use token directly)."""

    def claim_pairing(self, token: str, *, name: str, public_key_jwk: dict) -> dict:
        """Consume a live pairing token. Validate P-256 JWK. Create (or idempotently return active device with the same key) and return {"device_id", "capabilities", "owner", "token"} where token is the signed capability token. Raise IdentityError on invalid/expired/used token or bad key."""

    def verify_token(self, token: str | None) -> dict | None:
        """Verify signature/expiry/device active; return claims dict or None."""

    def verify_signature(self, device_id: str, message: bytes, signature_b64url: str) -> bool: ...
    def revoke(self, device_id: str) -> bool: ...
    def devices(self) -> list[dict]: ...  # public records without private data
```

## Pairing HTTP routes (`server/tizzai/live/gateway.py`)

`add_live_routes(app, host, identity, *, open_pairing=False, guard_offer=True)` installs the routes below (and `GET /api/live/health`) and requires the `view` capability to attach to `/api/live` (other capabilities are checked per message):

- `POST /api/pair/code` — body optional `{"capabilities": [...], "ttl": seconds}`. Owner-auth required: header `X-Tizzai-Owner: <owner_token>` (or `Authorization: Bearer <owner_token>`), unless `open_pairing=True` or env `TIZZAI_PAIRING_OPEN` is truthy. Returns `{"token", "code", "url_path": "/?pair=<token>", "expires_at", "capabilities"}`. 401 without owner auth; 400 for unknown capabilities.
- `POST /api/pair/claim` — body `{"token": str, "name": str, "public_key_jwk": dict}`. On success sets cookie `tizzai_device=<signed token>` (HttpOnly, SameSite=Lax, Path=/, secure when request scheme/forwarded proto is https) and returns `{"device_id", "name", "capabilities", "owner"}`. 400/401/422 JSON error with `{"error": ...}`.
- `GET /api/me` — returns `{"device_id", "name", "capabilities", "owner"}` for a valid cookie, else 401.
- `POST /api/devices/revoke` — body `{"device_id": str}`; owner-auth; returns `{"revoked": true}` or 404.
- WebSocket `/api/voice` (ADR-0007), installed when `add_live_routes(..., voice=bot)` is given the runner's bot: the voice over Pipecat's FastAPI WebSocket transport (protobuf frames, PCM 16 kHz in and 24 kHz out) instead of SmallWebRTC, running the same bot and session pipeline. It applies the `/api/offer` rules: an invalid or missing cookie closes `4401`; a device without `voice`, or a `session_id` query that names another device, closes `4403`. Connecting takes the voice lease like an offer; a lesson switch, `release-voice`, a revocation or another device taking the voice hangs it up. The board picks the transport with `?voice=webrtc|ws|auto` or `VITE_TIZZAI_VOICE` (default `auto`: WebRTC, then the WebSocket if it has not connected in 5 s).
- Any `/api/offer` (HTTP, including OPTIONS? only POST) when `guard_offer=True`: if cookie missing/invalid, return 401 `{"error": "pair this device first"}`; if no `voice` capability, 403; require `session_id` query equal to the token device (missing or different is 403), and guard PATCH `/api/offer` the same way. Also block `POST /start` (401) and guard `POST`/`PATCH /sessions/<id>/api/offer` so the paired device id is required, closing Pipecat's unauthenticated session-proxy route. Valid requests continue. Own logout not needed.

## WebSocket `/api/live`

Auth handshake, all JSON text:

1. Server verifies `tizzai_device` cookie token (`identity.verify_token`). If invalid: accept then close code `4401` (or reject before accept with 4401; tests accept either close code). If valid, sends `{"type":"challenge","nonce":"<b64url random bytes>"}`.
2. Client sends `{"type":"authenticate","signature":"<b64url ECDSA of nonce UTF-8 bytes>"}`. Server checks `identity.verify_signature(device, nonce.encode(), signature)`. Failure closes `4403`. Timeout ~5 s closes.
3. On success server sends first `attached`, then the current state snapshot messages. Attached:
   `{"type":"attached","device":"dev_...","owner":"own_...","capabilities":["view",...],"session":"<trace stem>"|null,"cursor":<journal seq int>,"clock":<protocol now float>,"voice_epoch":<int>}`
   `session` is the current session trace stem or `null` when none. `cursor` is that session journal's last seq (0 when none).
   Then, in order: board snapshot (`{"type":"board-snapshot","session":..., "seq":..., "ops":[...]}`; when no session: `{"type":"board-snapshot","session":null,"seq":0,"ops":[]}`), `{"type":"voice-lease","lease":{"holder":str|null,"epoch":int,"state":"idle"|"active"}}`, `{"type":"lesson","lesson":str|null}`.
4. Client -> server after auth:
   - `{"type":"clock-ping","id":<any>,"t0":<client seconds float>}` -> `{"type":"clock-pong","id":<id>,"t0":<t0>,"t1":<server clock float>,"t2":<server clock float>}`
   - `{"type":"start-lesson","request_id":<str|null>,"lesson":<id>,"confirm":<bool optional>}` -> server calls `host.start_lesson` (capability `control`). Reply `{"type":"start-result","request_id":<id>,"ok":true,"lesson":<id>}` or `{"type":"start-result","request_id":<id>,"ok":false,"running":<id>}` or `... "problems":[...]`. Missing `control` closes `4403` or returns `{"type":"error","error":"capability control required"}`; tests accept 4403 or error. Broadcast side effects from host may arrive before/around `start-result`.
   - `{"type":"pause"}` / `{"type":"resume"}` -> capability `control`; existing session button handling.
   - `{"type":"annotate","element":{...}}` / `{"type":"erase","id":str}` -> capability `annotate`; existing session handling.
   - `{"type":"release-voice"}` -> capability `voice`; server releases/cancels this device's voice if it is current holder.
   Board/session server -> client updates on the live link:
   - Board ops keep the existing shape and gain `"present_at": <protocol clock seconds>` on live links. Lead is `PRESENT_LEAD_SECONDS = 0.08` (now + 0.08). Snapshots are unchanged (no `present_at`).
   - A freeze board op (`op: "freeze"`, reason `interruption` or `pause`) is sent on live links as:
     `{"type":"cut","session":<id>,"seq":<board seq int>,"reason":"interruption"|"pause","at":<protocol clock float>,"freeze":<the board-op freeze message>}`
     The embedded `freeze` keeps its board sequence so clients can feed it through their board sequencer. Live links do not also receive a raw `board-op` for that freeze. Legacy links still receive raw freeze.
   - `{"type":"voice-lease","lease":{"holder":str|null,"epoch":int,"state":"idle"|"active"}}` on every lease change. Live links do not receive legacy `voice-device`; legacy links still do.
   - `{"type":"lesson","lesson":str|null}` on lesson changes (and in initial state).
5. Close: remove live link; record trace `device_detached` if a session exists; do not release a lease implicitly except through voice connection teardown/`release-voice` (host may release holder's lease when its WebRTC connection ends).

## Host integration (`server/tizzai/host.py` + `server/tizzai/live/`)

- `SessionClock` (`live/clock.py`): `now() -> float` monotonic seconds since construction; tests can patch/construct directly.
- `VoiceLease` (`live/leases.py`): `holder`, `epoch`; `acquire(device) -> dict` increments epoch and sets holder active; `release(device, epoch) -> bool` clears only when holder+epoch match; `revoke(epoch)`/`release_holder` helpers as needed; `snapshot() -> {"holder":..., "epoch":..., "state":"idle"|"active"}`. Host owns one `host.voice_lease`; `host.clock` is a `SessionClock`.
- `PathCandidate` (`live/paths.py`): dataclass with kind/url/rtt_ms/healthy/priority; `choose_path(candidates)` picks healthy by priority order local/direct > relay then lowest rtt; tests unit-cover. Gateway may include a path hint in `attached`? Not required; keep `attached` shape above exact. A `host.path_candidates()`/`gateway.paths` small helper optional.
- `SessionHost.connect_live(device, capabilities) -> LiveLink` returns a link whose `outbox` receives serialized messages; it must queue the current snapshot/lease/lesson exactly as legacy `connect` does, and register for broadcasts. `disconnect_live(link)`, `host.release_voice`/`drop_voice(device)`, and capability checks for live messages live in host/gateway as appropriate.
- Legacy links (`/api/board?device=...`) keep their exact current wire (existing tests must pass unchanged). Live links get new wire only.
- Trace/journal (`server/tizzai/trace.py`): each event gains `"session": <trace stem>` and `"seq": <int starting at 1>` (keep `t`/`type`/fields). `Trace` keeps in-memory events and exposes `cursor` (last seq) and `events_since(cursor)`; repository `read_trace` unchanged signature. Journal event additions: host records `cut` `{reason, board_seq, at}` once per freeze broadcast (before/at sending; do not double-record), `device_attached` `{device}`, `device_detached` `{device}`, and `voice_lease` `{holder, epoch, state}` on lease changes. Existing tests may see extra events only in live-host runs; headless tests must keep working.
- `fake_server.py`: constructs an `IdentityStore` in `TIZZAI_STATE_DIR` when set, else a temp state dir, enables open pairing (`TIZZAI_PAIRING_OPEN=1`) and adds live routes + offer guard; `/api/test/reset` keeps existing behavior (devices may persist).
- `bot.py`: production wiring loads `.env` into the environment before constructing `IdentityStore` (so `TIZZAI_STATE_DIR` / owner token / open-pairing settings match `tizzai-pair`), owner token auth, `add_live_routes`, and `serve` still installs `/api/offer` guard. Production `serve()` does not mount the legacy `/api/board` or `/api/session` routes; those exist only for legacy tests via `add_board_routes`. Make sure legacy `/api/board` tests that construct FastAPI manually without live routes still work.
- `session.py` / `voice_bot`: no pipeline rewrite required. Host `take_voice` acquires the lease, broadcasts lease, and cancels previous runner; `release_voice` releases only when runner still owns it; live lease epoch stored to fence stale releases. `voice_bot` receives device id from `/api/offer?session_id=`; guard middleware ensures it is a paired device with `voice` capability.

## Client (`web/src/`)

- `identity.ts`: IndexedDB-backed P-256 keypair (non-extractable private key; JWK public); `me()` GET `/api/me`; `claim(token, name)` POST `/api/pair/claim`; `signNonce(nonce)` ECDSA SHA-256 raw->b64url; `resetLocal` for tests maybe. Key/public JWK persisted across reloads; if cookie gone, pairing can re-claim using same key.
- `clock.ts`: `ClockSync`: `onPong(msg)` computes offset `((t1 - t0) + (t2 - t3)) / 2` using `performance.now()/1000`; `now()`, `offset`, `scheduleAt(serverTime, fn)` (timer; if already late run immediately; returns cancel).
- `liveLink.ts`: `liveLink({onMessage, onState, onUnauthorized})` connects `ws(s)://.../api/live`; handles challenge/auth; sends clock pings on attach and periodically (e.g. every 10 s, plus initial burst) and feeds pongs to clock (not forwarded to App); exposes `clock`, `deviceId`, `serverTime()`, `send(message)`, `startLesson(lesson, confirm) -> Promise<StartResult>`, `sendPing()`, `drop(ms)` (test hook forcing disconnect/reconnect after ms), `close()`, `pairedDevice`. State `"conectando" | "conectada" | "desconectada"` like old boardLink. On `attached` state becomes `"conectada"` (or after first state; tests wait `board` text). On close 4401/4403 or auth failure call `onUnauthorized` and stop retrying until caller reconnects.
- `App.tsx`: on load check `/api/me`; if unpaired show pairing UI (input token/code/link; handles `?pair=<token>` auto-claim; testids `pairing`, `pair-code`, `pair-submit`; after claim connect). When paired start liveLink; footer status `board` still "conectada"; add paired device maybe `data-testid="device"`. Handle `attached`, `board-snapshot`, `board-op` (with optional `present_at` and `cut`), `voice-lease` -> `voice` text (same Spanish strings: "Tienes la voz", "La voz está en otro dispositivo", "Nadie tiene la voz"), `lesson`, `start-result`. `takeVoice` unchanged endpoint `/api/offer?session_id=<device>`; when lease says another device has voice release local client (stop mic/audio). `releaseVoice`/Terminar sends `release-voice` then disconnects. `start` uses live link's startLesson (no HTTP `/api/session`); confirmation dialog unchanged. `annotate`/`erase`/pause/resume sent over live link. Tests keep `window.__tizzai` hooks (`receive`, `api`, `idle`, `dropBoard`, `micLive`) and may add `device`, `clockOffset`, `negotiated`.
- Existing Playwright tests must pair their browser contexts before expecting the board. Add/extend `web/tests/helpers.ts` (`open`/`pair` helper calling `POST /api/pair/code` then opening `/?pair=<token>`). Config fake server env enables open pairing. New live tests cover pairing required/one-time token, clock/rtt timing, cut freeze, capability/revocation if practical.

## Testing seam and commands

- Python: `uv sync --group dev --group ...` / `uv run pytest -q` (offline suite; excludes `live` marker). New tests under `server/tests/test_live_*.py`.
- Web: `cd web && npm ci && npx tsc --noEmit && npm run build` (build includes tsc) and `npx playwright test` after both sides are integrated. Playwright config must keep `workers: 1`, use test ports 7869/5199 by default and env overrides. Existing baseline on this machine had 2 timing-flaky tests (`test_the_trace_records_when_each_segment_starts_and_ends`, `test_a_shape_drawn_after_its_sentence_shows_as_late_in_the_trace`); check whether they pass alone before blaming protocol changes.
- No secrets in commits/issues/PRs; code/commits/PRs English, user-facing Spanish copy stays Spanish.
