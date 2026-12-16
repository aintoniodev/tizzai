# A live session protocol: identity, a causal journal, cuts and time

Tizzai today has three loose layers: an unauthenticated board WebSocket that gets board operations and snapshots, a separate WebRTC voice connection whose pipeline restarts when the voice moves, and a trace that records what happened. The picture in `GLOSSARY.md` asks for more: every device can carry the voice, any device can join or drop, and the tutor's speech and drawing should behave as one shared present.

This ADR moves the first slice of that picture into the protocol. It does not pretend to finish the whole vision: the browser sandbox still frames the transport, WebRTC still carries audio on its own clock, and every voice connection still runs its own speech-to-speech pipeline. Those are named as follow-up work below.

## Decision

We introduce the **Live Session Protocol** for the session server's devices. The server stays authoritative and the session still outlives voice connections. The protocol has five parts.

1. **Owner and device identity, with capability grants.** The server owns one long-lived P-256 keypair. Each device is enrolled once with a one-time pairing token and owns its own P-256 keypair. A device's private key is non-extractable in browser IndexedDB and signs a server challenge on every live WebSocket. The server issues a signed capability token in an HttpOnly cookie naming the device and its capabilities (`view`, `annotate`, `control`, `voice`). Revocation marks the device inactive; its token and socket stop working. No accounts, no third-party identity, no secrets in git.

2. **A causal journal.** The session trace is the session journal and the session's canonical history. Every event gets a `session` id (the trace file stem) and a `seq` starting at 1. Board operations keep their own board `seq` for `BoardSequence`, and the journal records the protocol facts around them (`device_attached`, `device_detached`, `voice_lease`, `cut`). The journal is append-only JSONL under `sessions/` and never leaves the machine. A device that connects gets the current state (board snapshot, voice lease, lesson) plus the journal cursor; a device that drops and reconnects gets a fresh snapshot. The trace checks continue to read the same files.

3. **A shared session clock.** A host-wide monotonic `SessionClock` gives protocol times in seconds. Clients measure the offset to it with `clock-ping`/`clock-pong` and schedule presentation against it. Live tutor board operations carry `present_at` (a small lead, 80 ms), and devices start their stroke animation at that shared instant rather than on arrival. `cut` messages carry the same clock. Audio presentation is not yet beat-scheduled; that is follow-up work.

4. **Cuts as protocol events.** When the board freezes for an interruption or a pause, live devices receive one `cut` message: it carries the freezing `board-op` (with its board `seq`), the reason and the protocol time. The client applies the freeze at once (a stroke in progress ends where it is; queued strokes appear whole) and the trace records a `cut` event once per freeze. The legacy board channel still receives the raw `freeze` operation. In the server pipeline, Gemini's interruption has already cancelled the reply before the cut is broadcast; the protocol makes the board and voice share one causal cut instead of two unrelated messages.

5. **Voice as a fenced capability lease.** A `VoiceLease` names at most one holder and increments an epoch every time a device takes the voice. The lease is broadcast as `voice-lease`. A stale release from an older epoch is ignored. The existing pipeline-per-connection behaviour stays for now: taking the voice still hangs up the previous runner and starts a new pipeline on the same session context. Moving the audio transport to a persistent session pipeline is follow-up work.

The protocol is served through `/api/live` and pairing routes (`/api/pair/code`, `/api/pair/claim`, `/api/me`, `/api/devices/revoke`). The old `/api/board` and `/api/session` routes stay as legacy adapters so the existing server tests keep describing the old seam. The client uses the new protocol. `/api/offer` is protected by the device capability cookie when the live gateway is installed.

`docs/protocol.md` is the exact wire and module contract for this slice. `server/tizzai/live/` holds the new pieces; `host.py` carries both legacy and live links; `trace.py` journals; `web/src/` gets the pairing and live-link client.

## Considered options

- **Use Tailscale identity or a LocalSend-style pairing.** Both tie trust to a path or an app. The protocol keeps identity and capabilities independent of the path so LAN, HTTPS over Tailscale, or a future relay are only transport adapters.
- **Encrypt the journal end-to-end inside the browser today.** The server is the learner's own laptop and holds the lesson, Gemini key and trace, so the trust boundary is already the laptop. The device keys prove which paired device is speaking and scope what it may do; host-to-device channel encryption is still the HTTPS layer.
- **Replace the WebRTC voice path with data-channel audio now.** That would be a second project. The lease and cut already give the expected externally observable handoff semantics without rewriting Pipecat's transport layer.
- **Build a full multipath mesh or PAKE in this slice.** Pairing tokens are high-entropy one-time bearer secrets delivered out of band; a PAKE and multipath adapters are deliberate next steps. `paths.py` establishes the path-selection seam and tests it.

## Consequences

- Pairing is required before a browser can open the board or take the voice. Local dev and the Playwright fake server have an explicit open-pairing mode; production uses the owner admin token from the state directory.
- The trace files gain `seq` and `session` fields. Existing trace readers ignore unknown fields; trace checks still work.
- The live wire differs from legacy: `voice-lease`, `cut`, `present_at`, `attached`, `start-result` and `clock-pong` are live-only. New tests cover the live wire and pairing; old tests cover the legacy routes.
- Legacy `/api/board` and `/api/session` are not mounted by the production `serve()`. They remain test adapters only, so unpaired or revoked devices cannot bypass capabilities.
- The live client ignores the RTVI board-op copy on the voice connection so the shared-clock `present_at` copy over `/api/live` always wins. Headless tests and legacy adapters still see RTVI.
- State (owner key, enrolled devices, owner token) lives under `TIZZAI_STATE_DIR` (default `~/.tizzai`), never in the repository.
- Remaining gaps to the full vision: persistent audio pipeline across voice handoff, beat-level audio + drawing schedule, LAN multicast/discovery, PAKE pairing, multipath/NAT traversal, offline journal merge, and native-shell secure-context alternatives. Each can land behind the existing protocol primitives without changing their names.
