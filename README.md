# Tizzai

A voice tutor that explains a topic by drawing on a hand-drawn whiteboard while it talks, and stops the moment you speak. Spanish first.

**Status:** pre-alpha. A walking skeleton runs: the tutor gives one segment out loud and draws its two shapes on a board shared by every paired device. The first slice of the live session protocol is in place: paired devices with scoped capabilities, an authenticated live channel, a causal journal, a shared presentation clock, atomic cuts and a fenced voice lease ([ADR-0006](docs/adr/0006-live-session-protocol.md), [docs/protocol.md](docs/protocol.md)). Still follow-up work: a persistent audio pipeline across voice handoff, beat-level audio and drawing sync, LAN discovery and multipath, PAKE pairing and a native shell. The spec and its tickets live in this repo's issues.

## What it will do

- **Talks and draws at once.** Each shape is drawn, stroke by stroke, as the tutor names it. A circle or pointer marks what it is talking about.
- **Follows a thread.** A lesson is prepared before the session: one idea per segment, a question at the end of each segment, and hints instead of answers.
- **Lets you interrupt.** Start speaking and the tutor goes quiet and the board freezes. It answers by drawing over the part you asked about.
- **Works on any device at once.** Open the same board on a laptop and an iPad, and annotate with a pencil. The tutor sees your marks. Either device can carry the voice.
- **Costs nothing to run.** It uses free tiers and open-source parts only.

## How it is built

- **Voice:** Gemini Live (speech-to-speech) through [Pipecat](https://github.com/pipecat-ai/pipecat). See [ADR-0001](docs/adr/0001-voice-runs-speech-to-speech-on-gemini-live.md).
- **Board:** [Excalidraw](https://github.com/excalidraw/excalidraw) with a stroke layer of our own. See [ADR-0002](docs/adr/0002-the-board-is-excalidraw-with-our-own-stroke-layer.md).
- **Lessons:** prepared ahead by a strong model and given live by the voice model. See [ADR-0003](docs/adr/0003-lessons-are-prepared-ahead-and-given-live.md).
- **Live session protocol:** paired devices hold scoped capabilities and connect over an authenticated channel. A causal journal, a shared presentation clock, atomic cuts and a fenced voice lease keep every device in step. See [ADR-0006](docs/adr/0006-live-session-protocol.md) and [docs/protocol.md](docs/protocol.md).

The words this project uses are defined in [GLOSSARY.md](GLOSSARY.md).

## Run it

You need [uv](https://docs.astral.sh/uv/), Node 22 or later, and a free Gemini API key from Google AI Studio.

1. Put the key in `.env` at the repository root (see `.env.example`):

   ```sh
   cp .env.example .env   # then set GEMINI_API_KEY
   ```

2. Start the session server (Pipecat, on http://localhost:7860):

   ```sh
   uv sync
   uv run tizzai
   ```

3. In a second terminal, start the board:

   ```sh
   cd web
   npm ci
   npm run dev
   ```

4. Pair the laptop before the board will connect. In a third terminal, with the server running, create a one-time pairing link:

   ```sh
   uv run tizzai-pair
   ```

   It prints a pairing URL and a short code. `--capabilities` limits the device to a subset of `view`, `annotate`, `control` and `voice` (all four by default). When pairing over Tailscale, add the board's HTTPS address with `--url-base https://<machine>.<tailnet>.ts.net`. Open the printed URL on the laptop or iPad, or paste its token or code into the Spanish pairing screen. Once pairing succeeds, the board connects on its own.

   Pairing tokens are one-time and expire after 5 minutes. With the server running in open-pairing dev mode (`TIZZAI_PAIRING_OPEN=1`), `POST /api/pair/code` creates one without the owner token. Pairing state (the owner key, paired devices and the owner token in `owner_token`) lives in `TIZZAI_STATE_DIR` (default `~/.tizzai`), never in the repository; never commit `.env` or the owner token.

5. Open http://localhost:5173 on the laptop, pick a lesson, press **Empezar la lección** and allow the microphone. The tutor opens with the lesson's narrative thread, then gives each segment out loud, drawing each shape just before it names it and closing with a check question.

Each paired device holds a capability set: `view` sees the board, `annotate` draws and erases on it, `control` starts, pauses and resumes a lesson, and `voice` takes the microphone and speaker. Unpaired and revoked devices cannot view the board, control the lesson or take the voice. Every device sees the same board. The device that pressed **Empezar la lección** starts the chosen lesson and is the voice device: it carries the microphone and the speaker. Any other device can take the voice with **Usar este dispositivo para la voz**; the first one lets go of its microphone and the tutor goes on from the new one. A device that drops and reconnects gets the whole board back. Every device's picker shows the lesson being given; choosing another one asks **¿Terminar la lección en curso?** on that device, and **Terminar y empezar** ends the session on every device and starts the new lesson.

To revoke a paired device, send its id to `POST /api/devices/revoke` with the owner token in the `X-Tizzai-Owner` header. The token is in the `owner_token` file under `TIZZAI_STATE_DIR` (default `~/.tizzai/owner_token`) or in `TIZZAI_OWNER_TOKEN`:

```sh
curl -X POST http://localhost:7860/api/devices/revoke \
  -H "Content-Type: application/json" \
  -H "X-Tizzai-Owner: $(cat "${TIZZAI_STATE_DIR:-$HOME/.tizzai}/owner_token")" \
  -d '{"device_id": "dev_..."}'
```

If you set `TIZZAI_OWNER_TOKEN` in the environment, use that value instead. A revoked device's token and socket stop working, and any voice it still held hangs up; pair it again with a new link to bring it back.

### Choosing the voice transport

The voice normally goes over WebRTC, whose audio travels by UDP. Some browsers reach the laptop only through a TCP proxy: the board works there, but WebRTC's voice sticks at "connecting". For those, the voice can ride a WebSocket on the board's own address instead (`/api/voice`, [ADR-0007](docs/adr/0007-the-voice-can-ride-a-websocket.md)). It costs a little latency, and it can stutter on a lossy network.

- `?voice=auto` (the default) tries WebRTC first, and moves to the WebSocket if WebRTC has not connected within 5 seconds.
- `?voice=ws` always uses the WebSocket, for example http://localhost:5173/?voice=ws.
- `?voice=webrtc` always uses WebRTC.

Add the parameter to the board's address, or set the default for every device when you start the board:

```sh
cd web
VITE_TIZZAI_VOICE=ws npm run dev
```

The parameter works with a pairing link too: `/?pair=<token>&voice=ws` pairs the device and uses the WebSocket voice on that page.

### On the iPad and other devices: HTTPS over Tailscale

Browsers allow the microphone only in a secure context: `localhost`, or HTTPS. Other devices reach the laptop over [Tailscale](https://tailscale.com), which gives the board an HTTPS address on your private network (your tailnet). Nothing is exposed to the internet. Tailscale is only the transport adapter: identity, capabilities and the live protocol stay the same, and the HTTPS requirement for the microphone is unchanged.

1. Install Tailscale on the laptop and on the iPad, and sign in to the same tailnet on both.
2. In the Tailscale admin console, on the **DNS** page, turn on **MagicDNS** and **HTTPS Certificates**.
3. Start the server and the board on the laptop (steps 2 and 3 above).
4. Publish the board on the tailnet, over HTTPS:

   ```sh
   tailscale serve --bg 5173
   tailscale serve status   # shows the address, https://<machine>.<tailnet>.ts.net
   ```

   Vite passes `/api` (the live connection, pairing and the voice offer) on to the session server, so this one address is all a device needs. The first request may take a few seconds while Tailscale gets the certificate.
5. Pair the laptop and the iPad with the board's tailnet address, so each pairing link opens the HTTPS board:

   ```sh
   uv run tizzai-pair --url-base https://<machine>.<tailnet>.ts.net
   ```

   Each link is single-use: run it once per device and open the printed URL on that device.
6. Open that address on the iPad in Safari, and on the laptop if you like, then start a lesson.
7. To stop publishing: `tailscale serve --https=443 off` (or `tailscale serve reset`).

The voice itself (WebRTC audio) does not go through `tailscale serve`: it travels straight between the device and the laptop over the tailnet, by UDP. If the iPad shows the board but never hears the tutor, check that the laptop's firewall lets UDP in on the Tailscale interface.

#### Manual check: pairing and revocation

The browser tests cover pairing, the shared clock, the atomic cut and the voice lease against the fake server. Pairing real devices over Tailscale and checking revocation across them needs a person:

1. With the board published as above, run `uv run tizzai-pair --url-base https://<machine>.<tailnet>.ts.net`, open the printed URL on the laptop and confirm the board connects.
2. Run it again for the iPad, open the new URL there and confirm both devices connect and show the same board.
3. Reopen either pairing URL in a new tab or private window: the spent link cannot pair another device. Try a fresh link left unused for 5 minutes and confirm it has expired.
4. Revoke one device with the curl command under [Run it](#run-it). The revoked device stops receiving the board and cannot start a lesson or take the voice; the other device keeps working.

#### Manual check: the iPad as the voice device

The tests cover the board on two devices and the switch of voice device, in headless Chromium. Safari's microphone on a real iPad needs a person:

1. With the board published and the laptop and iPad paired as above, open its `https://…ts.net` address on the laptop and on the iPad.
2. On the iPad, pick a lesson, press **Empezar la lección** and allow the microphone. The iPad shows **Tienes la voz**; the laptop shows **La voz está en otro dispositivo**.
3. The tutor speaks from the iPad and draws on both boards. Interrupt it by speaking to the iPad: it goes quiet and answers.
4. On the laptop, press **Usar este dispositivo para la voz**. The laptop now shows **Tienes la voz**, the iPad's microphone indicator goes off, and the tutor goes on from the laptop without starting over.
5. Press **Usar este dispositivo para la voz** on the iPad to move the voice back.
6. Turn the iPad's Wi-Fi off for a few seconds while the tutor draws, then on: the iPad's board catches up with the laptop's.

#### Manual check: annotating with the pencil

The tests draw with a synthetic pen in Chromium. A real Apple Pencil in Safari needs a person:

1. With the board published and both devices paired as above, open it on the laptop and on the iPad, and start a lesson from either device.
2. Once the tutor has drawn a shape and asked its check question, take the pencil on the iPad and draw a loop around that shape.
3. The loop shows on the laptop too, in blue, while the tutor's shapes stay in dark ink.
4. Within a few seconds the tutor says, in one short sentence, which shape you circled (for example "Has marcado el juez en la pizarra"), then goes on.
5. In the newest file in `sessions/`, the `annotation` event names the shape: `"description": "The learner circled \"Juez\" (juez)."`.
6. Erase the loop on the laptop (eraser tool): it leaves the iPad too, and the trace gets an `annotation_removed` event.

The model is Gemini 4 Live (`models/gemini-4-live`). To use Gemini 3.8 Live instead, set `TIZZAI_MODEL=models/gemini-3.8-live` in `.env`. Only these two free-tier Live models are accepted.

Gemini Live ends the learner's turn after 300 ms of silence, which brought the answer to about 1.1 s after the learner stops (1.4-1.9 s with Gemini's default). `TIZZAI_VAD_SILENCE_MS` changes the wait: a shorter one answers sooner but cuts off a learner who pauses mid-question. `TIZZAI_VAD_END_SENSITIVITY` (`high` or `low`) sets how readily Gemini ends the turn. The numbers are in [`server/tizzai/config.py`](server/tizzai/config.py).

## Lessons

A lesson is one YAML file; its id is its file name. The format is described at the top of [`server/tizzai/lesson.py`](server/tizzai/lesson.py), and [`lessons/`](lessons/) holds the public ones. Every lesson is checked before a session gives it: each segment states one idea in one sentence, draws at least one shape, has a check question, hints, and another way to explain its idea with a new drawing, and every shape it names is defined. The board lists broken lessons with their problems and will not start them.

In a session the tutor closes each segment with its check question. The server counts the missed answers: the first gets a hint, never the answer; the second gets the idea explained another way, with new shapes. Say so to skip a segment or go back to an earlier one. At the end, the recap zooms the board out to show everything and ties the ideas together.

To prepare a lesson, ask Claude Code for one ("prepara una lección sobre …", with the topic and its sources): the project skill [`prepare-lesson`](.agents/skills/prepare-lesson/SKILL.md) writes it in our own words, lists its sources and checks it. To check a lesson by hand:

```sh
uv run tizzai-check lessons/validar-un-juez.yaml      # also requires sources, and every shape named
uv run tizzai-check --private ~/tizzai-private-lessons/mi-leccion.yaml   # refuses a path inside the repo
uv run tizzai-check --private-folder                  # prints the private lessons folder
```

Private lessons live in a folder outside the repository (ADR-0004). Point Tizzai at it in `.env`:

```sh
TIZZAI_PRIVATE_LESSONS=~/tizzai-private-lessons
```

A folder inside the repository is refused.

A private lesson can back each claim with a verbatim quote from its source. Put the source's text (UTF-8, e.g. converted from a PDF with `pdftotext`) in the private folder, give the source an `id` and its `file` (relative to the folder), and add `cites: [{source, quote, where}]` to the sentence. `tizzai-check` then fails the lesson if a quote is not in the file. Matching ignores spacing and line breaks, the style of quotation marks and dashes, ligatures and line-end hyphenation, but not words, case or punctuation (see [`server/tizzai/quotes.py`](server/tizzai/quotes.py)). Public lessons quote nothing, and the tutor never sees the quotes. `TIZZAI_LESSON` names the lesson given when the board does not choose one (default `juez-en-dos-trazos`).

Every session writes its trace, one JSON event per line, to `sessions/`, which git does not track.

### Interruptions and pauses

Speak while the tutor speaks and it goes quiet: Gemini Live's voice detection cuts its reply, the server stops the audio and every board freezes (a stroke being drawn ends at once). The tutor is told the current segment and the shape under the signal, answers by drawing over it, then goes on with the segment from the sentence it was saying. A question outside the lesson gets a short answer and a way back.

To pause, say so ("para un momento") or press **Pausa** on any device; say "seguimos" or press **Seguir** to go on. While paused the board is frozen and the tutor stays silent.

#### Manual check: real interruption times

`uv run pytest -m live -s -k interruption` feeds a spoken question (Gemini reading it) as the microphone and prints the times. A real voice still needs a person:

1. `uv run tizzai` and `cd web && npm run dev`; open http://localhost:5173, start **Un juez en dos trazos** and allow the microphone. Use headphones, so the tutor does not hear itself.
2. While the tutor says its second sentence, ask out loud: "Perdona, ¿quién lee la respuesta?". The voice should stop and the board freeze at once; the tutor answers, signals the shape and goes back to the segment.
3. Ask something outside the lesson ("¿cuál es la capital de Francia?"): a short answer, then the tutor goes back to the lesson.
4. Say "para un momento": the tutor says a short okay and stays quiet, the board shows **En pausa**. Say "seguimos": it goes on. Do the same with the **Pausa** and **Seguir** buttons.
5. Stop the server and read the newest session's report, which times each interruption (see [Reviewing sessions](#reviewing-sessions)):

   ```sh
   uv run tizzai-report show
   ```

### Long sessions

Gemini Live closes each connection after about 10 minutes. The server turns on context compression, and when Gemini says a connection will close (GoAway) it reconnects at the end of the tutor's reply with the latest session resumption handle. If a connection drops without warning, it reconnects with the handle at once. The board stays on the server, so it carries on as it was. Each reconnection shows in the trace as `connection_closing` and `reconnection` events.

## Reviewing sessions

Every session writes its trace to `sessions/` on your machine; the repository never tracks that folder. `tizzai-report` reads the traces and holds your labels on them:

```sh
uv run tizzai-report show               # the quality-bar report on the newest session
uv run tizzai-report show T0930         # a session by its name, part of it, or a path
uv run tizzai-report label T0930 pass
uv run tizzai-report label T0930 fail --item interruption --note "kept talking over my question"
uv run tizzai-report list               # every session, its label, and how many checks it fails
uv run tizzai-report summary            # the labelled sessions' notes, grouped by what failed
```

The report gives each quality-bar item that code can verify a status and its numbers:

- **Sync**: shapes drawn after the start of the sentence that names them, in the same segment, and sentences about a shape already on the board with no signal on it. Each one is listed.
- **Interruption**: the slowest time from the learner starting to speak to the voice stopping (goal 300 ms). It is measured from voice detection, which hears speech about 180 ms late, so the real time is longer.
- **Answer**: the slowest time from the learner stopping to the answer starting (goal 1 s).
- **Check questions**: each segment visit asks its check question once.
- **Hints**: `LISTEN`. The trace shows each missed answer and the hint or another way the server gave, but not what the right answer sounds like, and the tutor speaks in its own words. So whether it gave the answer away needs your ear; the report prints what the tutor said after each miss.

`N/A` means the session had nothing to measure, such as no interruptions. Narrative thread, annotations and cost are not checked by code.

A label is your verdict on a session: `pass`, or `fail` with the quality-bar item that went wrong first (`--item`: narrative-thread, sync, interruption, answer, segments, annotations, cost or other) and a note on what happened. It is stored next to the trace as `sessions/<session>.label.json`, so it stays on the machine and is never committed. `summary` groups the notes of failed sessions by item, most frequent first, so failure modes stand out.

## Tests

```sh
uv run pytest            # whole sessions, headless, against a scripted fake voice model; no network
cd web && npx playwright test   # the board on a laptop and an iPad-sized device (headless Chromium),
                                # against the session server with a scripted fake tutor
```

The board tests start their own session server (port 7869) and Vite (port 5199). Set `TIZZAI_FAKE_SERVER_PORT` and `TIZZAI_WEB_PORT` to run several checkouts side by side.

The browser tests cover the live session protocol: pairing is required before the board connects and a pairing token is one-time, strokes start at the shared presentation clock, a pause or interruption arrives as one atomic cut, and the voice lease moves between devices. Real Safari on an iPad and real microphones still need the manual checks above.

`tizzai.annotation` decides what a learner's mark is about: which tutor shapes it encircles (a loop whose ends meet around the shape's centre and at least three quarters of its area), touches (any point within 10 px of the outline) or points at (an arrow's tip), and what it is near when it touches nothing. That description goes into the trace and to the tutor.

`tizzai.checks` holds the trace checks that `tizzai-report` runs. `late_shapes(read_trace(path))` lists shapes drawn after the start of a sentence, in the same segment, that names them. `unsignalled_sentences(read_trace(path))` lists sentences that talk about a shape already on the board but start without a signal on it. `interruptions(read_trace(path))` times each interruption: from the learner starting to speak to the tutor's voice stopping, and from the learner stopping to the answer starting (the event definitions are in `tizzai.trace`).

The live tier spends free quota and never runs in CI. Run it by hand:

```sh
uv run pytest -m live -s   # short real sessions on Gemini Live, no screen (one drops its connection mid-segment,
                           # one circles a shape, one is interrupted by a spoken question); prints the traces
# with the server running (uv run tizzai) and TIZZAI_OWNER_TOKEN set from
# "${TIZZAI_STATE_DIR:-$HOME/.tizzai}/owner_token" (or pairing left open):
cd web && npx playwright test -c playwright.live.config.ts   # real session over WebRTC, fake microphone
```

## Quality bar

Every session is measured against these targets. The times are goals still to be measured.

1. **Narrative thread.** The lesson reads as one story, each idea following from the last.
2. **Sync.** What the tutor names is being drawn while it names it (sentence-level in v1).
3. **Interruption.** When you speak, the voice stops within 300 ms and the board freezes.
4. **Answer.** The reply starts within 1 s, drawing over what you asked about.
5. **Segments.** One idea per segment, one check question per segment, hints instead of answers.
6. **Annotations.** You draw or point, from any device, and the tutor sees it.
7. **Cost.** 0 €.

## License

[Apache-2.0](LICENSE).
