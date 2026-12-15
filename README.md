# Tizzai

A voice tutor that explains a topic by drawing on a hand-drawn whiteboard while it talks, and stops the moment you speak. Spanish first.

**Status:** pre-alpha. A walking skeleton runs: the tutor gives one segment out loud on the laptop and draws its two shapes. The spec and its tickets live in this repo's issues.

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
   npm install
   npm run dev
   ```

4. Open http://localhost:5173 on the laptop, pick a lesson, press **Empezar la lección** and allow the microphone. The tutor opens with the lesson's narrative thread, then gives each segment out loud, drawing each shape just before it names it and closing with a check question.

The model is Gemini 4 Live (`models/gemini-4-live`). To use Gemini 3.8 Live instead, set `TIZZAI_MODEL=models/gemini-3.8-live` in `.env`. Only these two free-tier Live models are accepted.

## Lessons

A lesson is one YAML file; its id is its file name. The format is described at the top of [`server/tizzai/lesson.py`](server/tizzai/lesson.py), and [`lessons/`](lessons/) holds the public ones. Every lesson is checked before a session gives it: each segment states one idea in one sentence, draws at least one shape, and has a check question and hints, and every shape it names is defined. The board lists broken lessons with their problems and will not start them.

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

## Tests

```sh
uv run pytest            # whole sessions, headless, against a scripted fake voice model; no network
cd web && npx playwright test   # the board draws board operations stroke by stroke (headless Chromium)
```

The board tests start Vite on port 5173, or reuse one already running there. Set `TIZZAI_WEB_PORT` to run them on another port.

`tizzai.checks` holds the trace checks. `unsignalled_sentences(read_trace(path))` lists sentences that talk about a shape already on the board but start without a signal on it.

The live tier spends free quota and never runs in CI. Run it by hand:

```sh
uv run pytest -m live -s   # a short real session on Gemini Live, no screen; prints its trace
# with the server running (uv run tizzai):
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
