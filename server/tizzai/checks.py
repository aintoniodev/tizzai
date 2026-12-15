"""Trace checks: the quality bar items that code can verify on a session's trace.

Each check reads a trace (:func:`tizzai.trace.read_trace`) and returns what it
found wrong; an empty list means the session passes it.
"""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class UnsignalledSentence:
    """A sentence that talks about shapes already on the board with no signal on any of them."""

    sentence: str
    started_at: float
    shapes: tuple[str, ...]


def unsignalled_sentences(trace: list[dict]) -> list[UnsignalledSentence]:
    """Sentences about a shape already on the board that start without a signal on it.

    A sentence names a shape when it holds the shape's label as words, ignoring
    case and accents. The first sentence that names a shape after it is drawn
    introduces it: the stroke being drawn is where the learner looks, so that
    sentence needs no signal. A later sentence that names one or more shapes on
    the board, and introduces none, passes only if the signal at its start (the
    last ``signal`` before it, not cleared since) is on one of them.
    """
    labels: dict[str, str] = {}  # shape id -> label, for shapes on the board
    introduced: set[str] = set()
    signal_on: str | None = None
    found = []
    for event in _in_time_order(trace):
        if event["type"] == "board_op":
            op = event["op"]
            if op["op"] == "add-shape":
                labels[op["shape"]["id"]] = op["shape"]["label"]
            elif op["op"] == "signal":
                signal_on = op["shape_id"]
            elif op["op"] == "clear-signal":
                signal_on = None
        elif event["type"] == "tutor_sentence":
            named = [s for s, label in labels.items() if _names(event["text"], label)]
            new = [s for s in named if s not in introduced]
            introduced.update(new)
            if named and not new and signal_on not in named:
                found.append(UnsignalledSentence(event["text"], event["started_at"], tuple(named)))
    return found


def _in_time_order(trace: list[dict]) -> list[dict]:
    # A sentence is written when it ends; place it at the time it started.
    def when(event: dict) -> float:
        return event["started_at"] if event["type"] == "tutor_sentence" else event["t"]

    return sorted(trace, key=when)


def _names(text: str, label: str) -> bool:
    words = _plain(label)
    return bool(words) and re.search(rf"\b{re.escape(words)}\b", _plain(text)) is not None


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", without_accents))


@dataclass(frozen=True)
class Interruption:
    """One interruption, timed on the server's clock (seconds since the session started).

    - ``learner_started``: when the learner started speaking, the ``onset`` of the
      ``learner_started_speaking`` event that led to the interruption.
    - ``voice_stopped``: when the tutor's voice stopped, the first
      ``tutor_stopped_speaking`` after that.
    - ``learner_stopped``: when the learner stopped speaking, the ``end`` of the
      next ``learner_stopped_speaking``.
    - ``answer_started``: when the answer started, the first
      ``tutor_started_speaking`` after the learner stopped.
    - ``segment``: the segment the interruption cut; ``resumed_segment``: the
      segment at the end of the tutor's answering turn (its next
      ``tutor_stopped_speaking``, or the end of the session).

    A time is None when the trace never shows it.
    """

    at: float
    learner_started: float
    voice_stopped: float | None
    learner_stopped: float | None
    answer_started: float | None
    segment: str | None
    resumed_segment: str | None

    @property
    def stop_latency(self) -> float | None:
        """From the learner starting to speak to the tutor's voice stopping."""
        if self.voice_stopped is None:
            return None
        return self.voice_stopped - self.learner_started

    @property
    def answer_latency(self) -> float | None:
        """From the learner stopping to the tutor's answer starting."""
        if self.answer_started is None or self.learner_stopped is None:
            return None
        return self.answer_started - self.learner_stopped


def interruptions(trace: list[dict]) -> list[Interruption]:
    """Every time the learner cut the tutor off by speaking, with how fast the tutor reacted.

    An interruption is an ``interruption`` event caused by the learner (not by a
    pause). It belongs to the last ``learner_started_speaking`` before it.
    """
    found = []
    segment: str | None = None
    segments: list[str | None] = []  # the segment current at each event
    for event in trace:
        if event["type"] == "segment_started":
            segment = event["segment"]
        elif event["type"] == "segment_ended":
            segment = None
        segments.append(segment)

    def first(kind: str, after: int) -> int | None:
        return next((i for i in range(after + 1, len(trace)) if trace[i]["type"] == kind), None)

    for i, event in enumerate(trace):
        if event["type"] != "interruption" or event.get("cause", "learner") != "learner":
            continue
        started = next(
            (j for j in range(i, -1, -1) if trace[j]["type"] == "learner_started_speaking"), None
        )
        if started is None:
            continue
        onset = trace[started]["onset"]
        stopped_voice = next(
            (
                j
                for j in range(started, len(trace))
                if trace[j]["type"] == "tutor_stopped_speaking" and trace[j]["t"] >= onset
            ),
            None,
        )
        learner_stopped = first("learner_stopped_speaking", started)
        answer = first("tutor_started_speaking", learner_stopped) if learner_stopped else None
        answer_end = first("tutor_stopped_speaking", answer) if answer is not None else None
        found.append(
            Interruption(
                at=event["t"],
                learner_started=onset,
                voice_stopped=trace[stopped_voice]["t"] if stopped_voice is not None else None,
                learner_stopped=trace[learner_stopped]["end"] if learner_stopped else None,
                answer_started=trace[answer]["t"] if answer is not None else None,
                segment=segments[i],
                resumed_segment=segments[answer_end if answer_end is not None else -1]
                if answer is not None
                else None,
            )
        )
    return found
