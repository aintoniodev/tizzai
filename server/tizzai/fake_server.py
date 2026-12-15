"""The session server with a scripted fake tutor instead of Gemini Live: no network, no quota.

The board tests (``web/tests``) run against it, so they reach the server the way a
real device does. Run it with::

    TIZZAI_FAKE_SESSION=web/tests/fake/session.yaml uv run python -m tizzai.fake_server --port 7869

The session file names a lesson (relative to the file) and the fake tutor's
replies; each voice connection plays the next reply. Steps are ``{draw: <shape>}``
or ``{say: <text>, seconds: <audio length>}``. ``POST /api/test/reset`` ends the
session and starts the replies over.
"""

import os
import tempfile
from pathlib import Path

import yaml

from tizzai.host import SessionHost, serve, voice_bot
from tizzai.lesson import load_lesson
from tizzai.session import Session
from tizzai.testing import FAKE_MODEL, Call, FakeTutor, Say, draw, say


def _step(step: dict) -> Say | Call:
    if "draw" in step:
        return draw(str(step["draw"]))
    return say(str(step["say"]), float(step.get("seconds", 0.05)))


def main() -> None:
    from pipecat.runner.run import app

    session_file = Path(os.environ["TIZZAI_FAKE_SESSION"]).resolve()
    spec = yaml.safe_load(session_file.read_text(encoding="utf-8"))
    lesson = load_lesson(session_file.parent / spec["lesson"])
    replies = [[_step(s) for s in reply] for reply in spec["replies"]]
    trace_dir = Path(tempfile.mkdtemp(prefix="tizzai-fake-sessions-"))
    played = 0

    def fake_tutor(session: Session) -> FakeTutor:
        nonlocal played
        reply = replies[played] if played < len(replies) else []
        played += 1
        return FakeTutor(replies=[reply])

    host = SessionHost(lambda: Session(lesson, trace_dir=trace_dir, model=FAKE_MODEL))

    @app.post("/api/test/reset")
    async def reset() -> dict:
        nonlocal played
        await host.end_session()
        played = 0
        return {"ok": True}

    serve(host, voice_bot(host, fake_tutor))


if __name__ == "__main__":
    main()
