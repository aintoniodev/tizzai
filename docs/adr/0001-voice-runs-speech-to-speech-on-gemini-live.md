# Voice runs speech-to-speech on Gemini Live

The strongest learning effect we design for is a stroke appearing while its words are said. A cascade (speech-to-text, then Claude, then text-to-speech with word timings) would sync stroke and word exactly. But Claude has no realtime audio, and every text-to-speech service we found that gives word timings is paid. We chose Gemini Live speech-to-speech on its free tier, orchestrated by Pipecat. It gives zero cost, native interruption handling and low latency. The price is sentence-level sync: the tutor issues a non-blocking draw call just before the sentence that names the shape.

## Considered Options

- **Claude cascade with word-timed text-to-speech:** best sync, but paid.
- **Fully local cascade** (Parakeet, a local model, Kokoro): private and free, but a 6 GB GPU cannot hold a model good enough to teach, and Kokoro gives no word timings.
- **OpenAI Realtime:** no free tier.
- **LiveKit Agents instead of Pipecat:** needs a LiveKit server, and gives word timings only with paid text-to-speech. Pipecat's RTVI messages already carry draw commands to the browser.

## Consequences

- Outside the EEA, Google may use free-tier content and have people read it. Lessons and sessions carry no secrets and no personal data.
- Google's terms allow only paid services when an API client is offered to users in the EEA, Switzerland or the UK. Offering Tizzai to other people there means paying for Gemini or changing this decision.
- Word-level sync stays out of reach until a free source of speech timings exists.
