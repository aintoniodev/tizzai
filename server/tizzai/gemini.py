"""The live speech-to-speech service: Gemini Live through Pipecat (ADR-0001).

A session outlives its connections to Gemini Live. Google closes each connection
after about 10 minutes, and an audio session without context compression after
15. Tizzai turns compression on, resumes every new connection with the latest
session resumption handle, and records each reconnection in the trace.
"""

import asyncio

from google.genai.types import EndSensitivity, LiveServerMessage
from loguru import logger
from pipecat.services.google.gemini_live.llm import (
    ContextWindowCompressionParams,
    GeminiLiveLLMService,
    GeminiVADParams,
)

from tizzai.config import Config, EndOfTurn
from tizzai.session import Session

VOICE = "Charon"
LANGUAGES = {"es": "es-ES", "en": "en-US"}


# How long before the server's deadline a planned reconnection stops waiting for
# the tutor to finish its reply.
GO_AWAY_MARGIN_SECS = 2.0
# Used when a GoAway gives no time left.
GO_AWAY_DEFAULT_SECS = 10.0
# After a reconnection that cut the tutor off, how long to wait before asking it
# to carry on. Gemini 4 Live sometimes resumes the reply on its own about half a
# second after reconnecting; asking it while it speaks interrupts it.
RESUME_GRACE_SECS = 1.5


class GeminiLive(GeminiLiveLLMService):
    """Gemini Live, as a session needs it: Gemini 4 Live spoken to as 3.x, and reconnections.

    **Gemini 4 Live.**

    Pipecat 1.18 checks ``major == 3`` and so drives ``gemini-4-live`` with the
    Gemini 2.5 protocol. Seeded that way, gemini-4-live never starts speaking: the
    live test showed a connected session that stayed silent. Google documents
    gemini-4-live as keeping 3.8 Live's turn lifecycle and function calling, so
    Tizzai treats every major version from 3 on as 3.x. This overrides a private
    Pipecat property; pipecat-ai is pinned for that reason. Drop this class once
    Pipecat recognises Gemini 4.

    **Reconnections.** Pipecat 1.18 keeps the latest resumption handle and, when a
    connection drops, reconnects with it. It ignores GoAway, the server's notice
    that it will close the connection, so the tutor would be cut off mid-sentence
    when the connection ends. Here a GoAway starts a planned reconnection: it
    waits for the tutor's reply to end (or for the deadline to come close), then
    reconnects with the handle. A planned reconnection is not a failure, so it
    does not count towards Pipecat's limit of three failures in a row. Every
    reconnection is reported to the session. When one cut the tutor off, the
    session's note asks it to carry on, once it is not speaking. This overrides private Pipecat
    methods; pipecat-ai is pinned for that reason.
    """

    def __init__(self, *args, session: Session | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._tizzai_session = session
        self._reconnect_reason: str | None = None
        self._cut_off = False
        self._tutor_idle = asyncio.Event()
        self._tutor_idle.set()
        self._planned_reconnect: asyncio.Task | None = None
        self._carry_on: asyncio.Task | None = None

    @property
    def _is_gemini_3(self) -> bool:
        version = self._gemini_version
        return version is not None and version[0] >= 3

    # Reconnections.

    async def _handle_server_message(self, message: LiveServerMessage):
        await super()._handle_server_message(message)
        if message.go_away and not self._planned_reconnect:
            time_left = _seconds(message.go_away.time_left)
            if self._tizzai_session:
                self._tizzai_session.connection_closing(time_left)
            deadline = max(0.0, (time_left or GO_AWAY_DEFAULT_SECS) - GO_AWAY_MARGIN_SECS)
            self._planned_reconnect = self.create_task(self._reconnect_when_idle(deadline))

    async def _reconnect_when_idle(self, deadline: float) -> None:
        try:
            await asyncio.wait_for(self._tutor_idle.wait(), timeout=deadline)
        except TimeoutError:
            logger.warning("Gemini Live is closing the connection mid-reply; reconnecting now")
        self._cut_off = await self._end_reply()
        self._reconnect_reason = "go_away"
        await self._reconnect()

    async def stop(self, frame):
        await self._cancel_planned_reconnect()
        await super().stop(frame)

    async def cancel(self, frame):
        await self._cancel_planned_reconnect()
        await super().cancel(frame)

    async def cleanup(self):
        await self._cancel_planned_reconnect()
        await super().cleanup()

    async def _cancel_planned_reconnect(self) -> None:
        tasks = [self._planned_reconnect, self._carry_on]
        self._planned_reconnect = self._carry_on = None
        for task in tasks:
            if task and task is not asyncio.current_task():
                await self.cancel_task(task)

    async def _handle_connection_lost(self, error: Exception):
        self._cut_off = self._bot_is_responding
        self._reconnect_reason = "connection_lost"
        await super()._handle_connection_lost(error)

    async def _reconnect(self):
        await self._cancel_planned_reconnect()
        reason, self._reconnect_reason = self._reconnect_reason or "setup_changed", None
        if self._tizzai_session:
            self._tizzai_session.reconnecting(reason, self._session_resumption_handle)
        await super()._reconnect()

    async def _handle_session_ready(self, session):
        await super()._handle_session_ready(session)
        if self._cut_off:
            self._cut_off = False
            self._carry_on = self.create_task(self._ask_to_carry_on())

    async def _ask_to_carry_on(self) -> None:
        """Tell the tutor its reply was cut off, once it is not speaking.

        A resumed Gemini 4 Live sometimes finishes the cut-off sentence by itself
        and then stops, so the note waits for that reply to end rather than
        interrupting it.
        """
        await asyncio.sleep(RESUME_GRACE_SECS)
        await self._tutor_idle.wait()
        self._carry_on = None
        if not self._tizzai_session or not self._session:
            return
        note = self._tizzai_session.resume_note()
        try:
            await self._session.send_client_content(
                turns=[{"role": "user", "parts": [{"text": note}]}], turn_complete=True
            )
            if self._is_gemini_3:
                # Gemini 3.x runs no inference without a realtime input.
                await self._session.send_realtime_input(text=" ")
        except Exception as e:
            await self._handle_send_error(e)

    async def _end_reply(self) -> bool:
        """End the tutor's reply here, if one is going on; return whether one was."""
        responding = self._bot_is_responding
        await self._end_cut_off_bot_turn()
        return responding

    async def _set_bot_is_responding(self, responding: bool):
        await super()._set_bot_is_responding(responding)
        if self._bot_is_responding:
            self._tutor_idle.clear()
        else:
            self._tutor_idle.set()


def _seconds(duration: str | None) -> float | None:
    """A protobuf duration such as ``"50s"`` or ``"1.5s"``, in seconds."""
    if not duration:
        return None
    try:
        return float(duration.removesuffix("s"))
    except ValueError:
        return None


def _vad(end_of_turn: EndOfTurn) -> GeminiVADParams | None:
    """Gemini Live's voice detection settings; None keeps all of Gemini's defaults."""
    if end_of_turn.silence_ms is None and end_of_turn.sensitivity is None:
        return None
    sensitivity = {
        "high": EndSensitivity.END_SENSITIVITY_HIGH,
        "low": EndSensitivity.END_SENSITIVITY_LOW,
    }.get(end_of_turn.sensitivity or "")
    return GeminiVADParams(silence_duration_ms=end_of_turn.silence_ms, end_sensitivity=sensitivity)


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
            # A sliding window keeps the context under the limit, so an audio
            # session can go past 15 minutes. The trigger is the API default.
            context_window_compression=ContextWindowCompressionParams(enabled=True),
            vad=_vad(config.end_of_turn),
        ),
        tools=session.tools(),
        session=session,
    )
