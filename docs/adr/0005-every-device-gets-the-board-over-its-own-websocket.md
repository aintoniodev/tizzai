# Every device gets the board over its own WebSocket

The spec sends board operations as Pipecat RTVI messages. But RTVI rides on the voice connection, and a session has one voice device: the other devices show the board only, with no microphone and no Gemini connection of their own. So every device opens a plain WebSocket to the session server at `/api/board`. On connect it gets a snapshot of the board (the operations so far, in order), then every operation live, with its sequence number. The voice device also keeps getting the operations as RTVI messages; a device applies each sequence number once, in order, whichever channel brings it first. The same WebSocket carries who has the voice, and carries the learner's annotations to the server, which makes each one a board operation like the tutor's.

## Considered Options

- **A WebRTC connection per device:** Pipecat's runner starts a pipeline, and a Gemini Live session, for each connection: one per device would spend free quota and talk over itself.
- **Server-sent events:** one-way; annotations need the way back.

## Consequences

- The snapshot is the operation log, so new operation kinds and annotations are in it with no change to the mechanism. A long session could compact it later without changing what devices do.
- Switching the voice device starts a new pipeline, and a new Gemini Live connection, on the same session: the same board, trace and conversation context. The tutor is told the voice moved and goes on from where it stopped.
- A device applies a snapshot at once, without the stroke animation; only live operations are drawn stroke by stroke. The current signal is the last `signal` not followed by `clear-signal`, so it comes back with the snapshot too.
- The session outlives its voice connections, so the lesson is chosen on the session, not on the offer: the device that starts a lesson posts it to `/api/session` before its WebRTC offer (Pipecat's offer route drops the offer's request data). Choosing another lesson while a session runs is refused (`409`) until the learner confirms on that device (`"confirm": true`); then the session ends and every device gets the new session's board. The board WebSocket also says which lesson the session gives, so every device's picker shows it.
- Sequence numbers start again at 0 in each session, so every snapshot and operation also names its session. A device drops buffered or late operations from a session other than the one its last snapshot came from.
