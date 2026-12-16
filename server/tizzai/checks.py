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


def one_check_question_per_segment(trace: list[dict]) -> list[str]:
    """Each time a segment is given, it closes with exactly one check question.

    A visit the learner cut short, by asking to skip it or go back, may end without
    its question; it still may not ask it twice.
    """
    problems = []
    segment: str | None = None
    asked = 0
    for event in trace:
        kind = event["type"]
        if kind == "segment_started":
            segment, asked = event["segment"], 0
        elif kind == "check_question" and event.get("segment") == segment:
            asked += 1
        elif kind == "segment_ended" and segment is not None:
            left_early = event.get("learner_asked", False)
            if asked > 1:
                problems.append(f"segment {segment!r} asked its check question {asked} times")
            elif asked == 0 and not left_early:
                problems.append(f"segment {segment!r} never asked its check question")
            segment = None
    return problems
