"""The live speech-to-speech service: Gemini Live through Pipecat (ADR-0001)."""

from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService

from tizzai.config import Config
from tizzai.session import Session

VOICE = "Charon"
LANGUAGES = {"es": "es-ES", "en": "en-US"}


class GeminiLive(GeminiLiveLLMService):
    """Gemini Live, with Gemini 4 Live taken as a member of the 3.x protocol family.

    Pipecat 1.18 checks ``major == 3`` and so drives ``gemini-4-live`` with the
    Gemini 2.5 protocol. Seeded that way, gemini-4-live never starts speaking: the
    live test showed a connected session that stayed silent. Google documents
    gemini-4-live as keeping 3.8 Live's turn lifecycle and function calling, so
    Tizzai treats every major version from 3 on as 3.x. This overrides a private
    Pipecat property; pipecat-ai is pinned for that reason. Drop this class once
    Pipecat recognises Gemini 4.
    """

    @property
    def _is_gemini_3(self) -> bool:
        version = self._gemini_version
        return version is not None and version[0] >= 3


def gemini_live(config: Config, session: Session) -> GeminiLiveLLMService:
    # Thinking stays unset: with gemini-4-live, Pipecat 1.18 does not gate turns on
    # interaction_status, which thinking levels above MINIMAL need.
    return GeminiLive(
        api_key=config.api_key,
        settings=GeminiLiveLLMService.Settings(
            model=config.model,
            system_instruction=session.instructions(),
            voice=VOICE,
            language=LANGUAGES.get(session.lesson.language, session.lesson.language),
        ),
        tools=session.tools(),
    )
