"""The session trace: an append-only event log per session, timed by one clock on the server.

Each line of the file is one JSON event with ``t``, the seconds since the session
started on the server's monotonic clock, ``type``, ``session`` (the trace file stem)
and ``seq`` (the journal sequence, starting at 1). Event types so far:

- ``session_refused``: ``lesson``, ``problems``. The lesson was broken; nothing follows.
- ``session_started``: ``lesson``, ``model``.
- ``tutor_sentence``: ``text`` and ``started_at`` (when its first words arrived).
  Written once the sentence is complete, so ``t`` is when it ended. These are the
  words that left the session for the speaker: speech silenced by a pause is not
  recorded. A sentence cut by an interruption is written, cut, when it is cut.
- ``model_markup``: ``text``, ``recovered``. Markup the model wrote into its speech
  instead of speaking, such as a tool call written as text or a stray ``<silent``
  (:mod:`tizzai.markup`). It is taken out of ``tutor_sentence``. ``recovered`` lists
  the written calls the session applied (``name``, ``arguments``): a draw of a shape
  not yet on the board, or a move to another segment.
- ``tutor_started_speaking`` / ``tutor_stopped_speaking``: tutor audio started or
  stopped playing out of the output transport. **Voice stopped** is the first
  ``tutor_stopped_speaking`` after the learner starts speaking; **answer started**
  is the first ``tutor_started_speaking`` after the learner stops.
- ``learner_started_speaking``: ``onset``. **Learner started speaking** is
  ``onset``: when the server's voice detection heard speech begin (``t``, when it
  was sure, minus the speech it needed to be sure). Live, that is Silero on the
  voice device's microphone audio; it only marks the time and never interrupts.
- ``learner_stopped_speaking``: ``end``, when the learner's speech ended, worked
  out the same way.
- ``tool_call``: ``name``, ``arguments``.
- ``board_op``: ``op``, the board operation sent to the devices (see
  :mod:`tizzai.board` for the operations).
- ``tool_refused``: ``name``, ``error``: a tool call the board could not take,
  such as a signal on a shape not drawn yet, or a missed answer reported again
  before the learner spoke again. No board operation follows it.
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
- ``interruption``: ``cause``. The tutor's reply was cut off: by the learner
  speaking (``learner``, the speech-to-speech service's own voice detection) or by
  the pause button (``pause``).
- ``question_context``: ``segment``, ``signal_on``, ``last_drawn``,
  ``latest_annotation``, ``next_line`` (the segment's first sentence the tutor had
  not said in full): what the session told the tutor the learner's question is
  about, and where to go on from, at an interruption.
- ``paused`` / ``resumed``: ``by`` (voice or button).
- ``annotation``: ``device``, ``id``, ``kind``, ``description`` (the sentence the
  tutor is given), ``encircles``, ``touches``, ``points_at``, ``near`` (shape
  ids) and ``text``: the learner drew or changed a mark. Its ``board_op``
  (``annotation-added``) comes just before it.
- ``annotation_removed``: ``device``, ``id``: the learner erased a mark.
- ``voice_device``: ``device``, the device that now carries the microphone and
  speaker (``None`` when no device does).
- ``voice_lease``: ``holder``, ``epoch``, ``state``: the fenced voice lease changed.
- ``device_attached`` / ``device_detached``: ``device``: a device joined or left the
  session (Live Session Protocol).
- ``cut``: ``reason``, ``board_seq``, ``at``: the board froze for an interruption or
  a pause; recorded once per freeze broadcast.
- ``connection_closing``: ``time_left`` (seconds, or null): Gemini Live has said
  it will close the connection (GoAway).
- ``reconnection``: ``reason`` (``go_away``, ``connection_lost`` or
  ``setup_changed``) and ``resumption_handle`` (null when there was none, and
  Gemini starts a new session seeded from the conversation so far). Written as
  the new connection opens; the board and the trace carry on across it.
- ``session_ended``.

The trace never leaves the machine; sessions are written under ``sessions/``,
which the repository does not track. The owner's labels sit next to them (see
:mod:`tizzai.report`).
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
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection


class Trace:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.session = path.stem
        self._started = time.monotonic_ns()
        existing = read_trace(path) if path.exists() else []
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")
        self._events: list[dict] = list(existing)
        self._seq = max((int(event.get("seq", 0)) for event in existing), default=0)

    @classmethod
    def create(cls, trace_dir: Path, lesson_id: str) -> "Trace":
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        return cls(Path(trace_dir) / f"{stamp}-{lesson_id}.jsonl")

    def now(self) -> float:
        return (time.monotonic_ns() - self._started) / 1e9

    @property
    def cursor(self) -> int:
        """The journal sequence number of the last event, or 0 when none was written."""
        return self._seq

    @property
    def events(self) -> list[dict]:
        """The events kept in memory, in order."""
        return list(self._events)

    def events_since(self, cursor: int = 0) -> list[dict]:
        """The events written after ``cursor`` (exclusive)."""
        return [event for event in self._events if event.get("seq", 0) > cursor]

    def record(self, type: str, **fields) -> dict:
        self._seq += 1
        event = {
            "t": round(self.now(), 6),
            "type": type,
            "session": self.session,
            "seq": self._seq,
            **fields,
        }
        self._events.append(event)
        self._file.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._file.flush()
        return event

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()


def read_trace(path: Path | str) -> list[dict]:
    """A trace's events. A last line cut off (a server killed mid-write) is left out."""
    lines = [line for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    events = []
    for index, line in enumerate(lines):
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            if index < len(lines) - 1:
                raise
    return events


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
        frame = data.frame
        if isinstance(frame, TTSTextFrame):
            # The words the learner hears: those the session lets out to the speaker.
            if getattr(data.source, "lets_speech_out", False):
                self._add_words(frame.text, joined=frame.includes_inter_frame_spaces)
            return
        if not data.first_push:
            return
        elif isinstance(frame, (TTSStoppedFrame, LLMFullResponseEndFrame)):
            self._end_sentence()
        elif isinstance(frame, TranscriptionFrame):
            self._trace.record("learner_said", text=frame.text)
        elif data.direction == FrameDirection.UPSTREAM:
            # Interruptions and speaking frames are pushed both ways; keep one.
            return
        elif isinstance(frame, InterruptionFrame):
            self._end_sentence()
            cause = "pause" if type(frame).__name__ == "PauseInterruptionFrame" else "learner"
            self._trace.record("interruption", cause=cause)
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            now = self._trace.now()
            self._trace.record("learner_started_speaking", onset=round(now - frame.start_secs, 6))
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            now = self._trace.now()
            self._trace.record("learner_stopped_speaking", end=round(now - frame.stop_secs, 6))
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
