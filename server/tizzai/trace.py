"""The session trace: an append-only event log per session, timed by one clock on the server.

Each line of the file is one JSON event with ``t``, the seconds since the session
started on the server's monotonic clock, and ``type``. Event types so far:

- ``session_refused``: ``lesson``, ``problems``. The lesson was broken; nothing follows.
- ``session_started``: ``lesson``, ``model``.
- ``tutor_sentence``: ``text`` and ``started_at`` (when its first words arrived).
  Written once the sentence is complete, so ``t`` is when it ended.
- ``tutor_started_speaking`` / ``tutor_stopped_speaking``: tutor audio started or
  stopped playing out of the output transport.
- ``tool_call``: ``name``, ``arguments``.
- ``board_op``: ``op``, the board operation sent to the devices (see
  :mod:`tizzai.board` for the operations).
- ``tool_refused``: ``name``, ``error``: a tool call the board could not take,
  such as a signal on a shape not drawn yet. No board operation follows it.
- ``segment_started`` / ``segment_ended``: ``segment``. A segment starts when the
  tutor goes to it and ends when it goes to another one, at the recap, or when the
  session ends. Both carry ``learner_asked: true`` when the learner asked for the
  move (to skip a segment or go back to an earlier one).
- ``check_question``: ``segment``. The tutor is about to ask that segment's check question.
- ``answer_missed``: ``segment``, ``misses`` (how many so far in this visit to the segment).
- ``hint``: ``segment``, ``text``. The hint the server gave the tutor to say.
- ``another_way``: ``segment``. The server told the tutor to explain the idea another
  way, drawing the segment's another-way shapes.
- ``recap_started``. Followed by the ``fit-board`` board operation.
- ``learner_said``: ``text``.
- ``interruption``.
- ``annotation``: ``device``, ``id``, ``kind``, ``description`` (the sentence the
  tutor is given), ``encircles``, ``touches``, ``points_at``, ``near`` (shape
  ids) and ``text``: the learner drew or changed a mark. Its ``board_op``
  (``annotation-added``) comes just before it.
- ``annotation_removed``: ``device``, ``id``: the learner erased a mark.
- ``voice_device``: ``device``, the device that now carries the microphone and
  speaker (``None`` when no device does).
- ``connection_closing``: ``time_left`` (seconds, or null): Gemini Live has said
  it will close the connection (GoAway).
- ``reconnection``: ``reason`` (``go_away``, ``connection_lost`` or
  ``setup_changed``) and ``resumption_handle`` (null when there was none, and
  Gemini starts a new session seeded from the conversation so far). Written as
  the new connection opens; the board and the trace carry on across it.
- ``session_ended``.

The trace never leaves the machine; sessions are written under ``sessions/``,
which the repository does not track.
"""

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    TranscriptionFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection


class Trace:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._started = time.monotonic_ns()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")

    @classmethod
    def create(cls, trace_dir: Path, lesson_id: str) -> "Trace":
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        return cls(Path(trace_dir) / f"{stamp}-{lesson_id}.jsonl")

    def now(self) -> float:
        return (time.monotonic_ns() - self._started) / 1e9

    def record(self, type: str, **fields) -> dict:
        event = {"t": round(self.now(), 6), "type": type, **fields}
        self._file.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._file.flush()
        return event

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()


def read_trace(path: Path | str) -> list[dict]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# A sentence ends at . ! ? or …, maybe followed by closing quotes or brackets, then a space.
_SENTENCE_END = re.compile(r"[.!?…]['\"»)\]]*(?=\s|$)")


class TraceObserver(BaseObserver):
    """Writes what the tutor says and hears into the trace, as the frames pass.

    Gemini Live sends the tutor's words as transcription chunks with no word
    timings (ADR-0001). This observer joins the chunks into sentences and stamps
    each sentence with the time its first chunk arrived.
    """

    def __init__(self, trace: Trace) -> None:
        super().__init__()
        self._trace = trace
        self._sentence = ""
        self._sentence_started: float | None = None

    async def on_push_frame(self, data: FramePushed) -> None:
        if not data.first_push:
            return
        frame = data.frame
        if isinstance(frame, TTSTextFrame):
            self._add_words(frame.text, joined=frame.includes_inter_frame_spaces)
        elif isinstance(frame, (TTSStoppedFrame, LLMFullResponseEndFrame)):
            self._end_sentence()
        elif isinstance(frame, InterruptionFrame):
            self._end_sentence()
            self._trace.record("interruption")
        elif isinstance(frame, TranscriptionFrame):
            self._trace.record("learner_said", text=frame.text)
        elif data.direction == FrameDirection.UPSTREAM:
            # The output transport pushes its speaking frames both ways; keep one.
            return
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._trace.record("tutor_started_speaking")
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._trace.record("tutor_stopped_speaking")

    def _add_words(self, text: str, *, joined: bool) -> None:
        now = self._trace.now()
        if self._sentence and not joined:
            text = " " + text
        while text:
            if self._sentence_started is None:
                if not text.strip():
                    return
                self._sentence_started = now
            end = _SENTENCE_END.search(text)
            if end is None:
                self._sentence += text
                return
            self._sentence += text[: end.end()]
            text = text[end.end() :]
            self._end_sentence()

    def _end_sentence(self) -> None:
        text = self._sentence.strip()
        if text:
            self._trace.record(
                "tutor_sentence", text=text, started_at=round(self._sentence_started, 6)
            )
        self._sentence = ""
        self._sentence_started = None
