"""The session server with a scripted fake tutor instead of Gemini Live: no network, no quota.

The board tests (``web/tests``) run against it, so they reach the server the way a
real device does. Run it with::

    TIZZAI_FAKE_SESSION=web/tests/fake/session.yaml uv run python -m tizzai.fake_server --port 7869

The session file names a folder of lessons (relative to the file), optionally a
folder of private lessons, which the server copies outside the repository and sets
as ``TIZZAI_PRIVATE_LESSONS`` (ADR-0004), the default lesson, and the fake tutor's
replies for each lesson; each voice connection plays the next reply of the session's
lesson. Steps are ``{draw: <shape>}`` or
``{say: <text>, seconds: <audio length>}``. ``POST /api/test/reset`` ends the
session; a new session starts its replies over.
"""

import os
import shutil
import tempfile
from pathlib import Path

import yaml

from tizzai.bot import lesson_routes
from tizzai.host import SessionHost, serve, voice_bot
from tizzai.lessons import LessonCatalog
from tizzai.live.identity import IdentityStore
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
    private = None
    if spec.get("private"):
        private = Path(tempfile.mkdtemp(prefix="tizzai-fake-private-")) / "lessons"
        shutil.copytree(session_file.parent / spec["private"], private)
        os.environ["TIZZAI_PRIVATE_LESSONS"] = str(private)
    catalog = LessonCatalog(session_file.parent / spec["lessons"], private)
    replies = {
        lesson: [[_step(s) for s in reply] for reply in lesson_replies]
        for lesson, lesson_replies in spec["replies"].items()
    }
    trace_dir = Path(tempfile.mkdtemp(prefix="tizzai-fake-sessions-"))
    state_dir = Path(
        os.environ.get("TIZZAI_STATE_DIR") or tempfile.mkdtemp(prefix="tizzai-fake-state-")
    )
    identity = IdentityStore(state_dir)
    os.environ["TIZZAI_PAIRING_OPEN"] = "1"
    played: dict[int, int] = {}  # replies played, by session

    def fake_tutor(session: Session) -> FakeTutor:
        lesson_replies = replies.get(session.lesson.id, [])
        n = played.get(id(session), 0)
        played[id(session)] = n + 1
        return FakeTutor(replies=[lesson_replies[n] if n < len(lesson_replies) else []])

    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or spec["default"]), trace_dir=trace_dir, model=FAKE_MODEL
        )
    )

    @app.post("/api/test/reset")
    async def reset() -> dict:
        await host.end_session()
        played.clear()
        return {"ok": True}

    serve(
        host,
        voice_bot(host, fake_tutor),
        lesson_routes(catalog),
        identity=identity,
        open_pairing=True,
    )


if __name__ == "__main__":
    main()
