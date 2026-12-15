# Tizzai

A voice tutor that explains a topic by drawing on a hand-drawn whiteboard while it talks, and stops the moment you speak. Spanish first.

**Status:** pre-alpha. Nothing runs yet. The spec and its tickets live in this repo's issues.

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
