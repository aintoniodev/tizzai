"""The live session server: Gemini Live over SmallWebRTC, with a board shared by every device.

Run it with ``uv run tizzai`` (see the README). It serves Pipecat's runner on
http://localhost:7860. The board lists the lessons at ``/api/lessons``; the device
that starts a lesson posts its choice to ``/api/session`` (``{"lesson": "<id>"}``),
then its WebRTC offer to ``/api/offer``. Every device opens the board WebSocket at
``/api/board`` (:mod:`tizzai.host`).
"""

from dotenv import load_dotenv
from fastapi import APIRouter

from tizzai.config import REPO_ROOT, load_config
from tizzai.gemini import gemini_live
from tizzai.host import SessionHost, serve, voice_bot
from tizzai.lessons import LessonCatalog
from tizzai.live.identity import IdentityStore
from tizzai.session import Session


def lesson_routes(catalog: LessonCatalog) -> APIRouter:
    router = APIRouter()

    @router.get("/api/lessons")
    def lessons() -> list[dict]:
        """Every lesson for the picker; a lesson with problems is listed but cannot start."""
        return [entry.to_json() for entry in catalog.entries()]

    return router


def main() -> None:
    # Identity settings (TIZZAI_STATE_DIR, owner token, pairing) can come from .env too.
    load_dotenv(REPO_ROOT / ".env")
    config = load_config()
    catalog = LessonCatalog(config.public_lessons, config.private_lessons)
    host = SessionHost(
        lambda lesson: Session(
            catalog.path(lesson or config.default_lesson),
            trace_dir=config.trace_dir,
            model=config.model,
        )
    )
    serve(
        host,
        voice_bot(host, lambda session: gemini_live(config, session)),
        lesson_routes(catalog),
        identity=IdentityStore(),
    )


if __name__ == "__main__":
    main()
