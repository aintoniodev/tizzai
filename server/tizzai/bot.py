"""The live session server: Gemini Live over SmallWebRTC, with a board shared by every device.

Run it with ``uv run tizzai`` (see the README). It serves Pipecat's runner on
http://localhost:7860: every device opens the board WebSocket at ``/api/board``,
and the voice device posts its WebRTC offer to ``/api/offer`` (:mod:`tizzai.host`).
"""

from tizzai.config import load_config
from tizzai.gemini import gemini_live
from tizzai.host import SessionHost, serve, voice_bot
from tizzai.lesson import load_lesson
from tizzai.session import Session


def main() -> None:
    config = load_config()
    host = SessionHost(
        lambda: Session(
            load_lesson(config.lesson_path), trace_dir=config.trace_dir, model=config.model
        )
    )
    serve(host, voice_bot(host, lambda session: gemini_live(config, session)))


if __name__ == "__main__":
    main()
