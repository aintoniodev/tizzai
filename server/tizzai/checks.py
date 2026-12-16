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


@dataclass(frozen=True)
class LateShape:
    """A shape drawn after the start of a sentence that names it."""

    shape: str
    sentence: str
    started_at: float
    drawn_at: float

    @property
    def lag(self) -> float:
        """How long after the sentence started the shape was drawn."""
        return self.drawn_at - self.started_at


def late_shapes(trace: list[dict]) -> list[LateShape]:
    """Shapes drawn after the start of a sentence, in the same segment, that names them.

    Sync asks that every shape a sentence names is drawn no later than the start of
    that sentence. A sentence names a shape as in :func:`unsignalled_sentences`. Only
    sentences of the segment visit in which the shape is drawn count: the opening
    sentence, and a recap, name shapes on purpose with nothing to draw. A shape drawn
    outside any segment is not checked.
    """
    found = []
    said: list[dict] | None = None  # the sentences of the current segment visit
    for event in _in_time_order(trace):
        kind = event["type"]
        if kind == "segment_started":
            said = []
        elif kind in ("segment_ended", "recap_started"):
            said = None
        elif kind == "tutor_sentence" and said is not None:
            said.append(event)
        elif kind == "board_op" and event["op"]["op"] == "add-shape" and said is not None:
            shape = event["op"]["shape"]
            naming = next((s for s in said if _names(s["text"], shape["label"])), None)
            if naming is not None:
                found.append(
                    LateShape(shape["id"], naming["text"], naming["started_at"], event["t"])
                )
    return found


@dataclass(frozen=True)
class UnnamedShape:
    """A shape drawn in a segment visit that no sentence of that visit names."""

    shape: str
    segment: str
    drawn_at: float


def unnamed_shapes(trace: list[dict]) -> list[UnnamedShape]:
    """Shapes drawn in a segment visit and never named by a sentence of that visit.

    A sentence names a shape as in :func:`unsignalled_sentences`. Each lesson sentence
    that draws a shape names it, so an unnamed shape usually means the tutor skipped
    its sentence (or its words never reached the trace). A shape drawn outside any
    segment is not checked.
    """
    found = []
    segment: str | None = None
    drawn: list[tuple[dict, float]] = []
    said: list[str] = []

    def end_visit() -> None:
        for shape, at in drawn:
            if not any(_names(text, shape["label"]) for text in said):
                found.append(UnnamedShape(shape["id"], segment, at))

    for event in _in_time_order(trace):
        kind = event["type"]
        if kind == "segment_started":
            if segment is not None:
                end_visit()
            segment, drawn, said = event["segment"], [], []
        elif kind in ("segment_ended", "recap_started") and segment is not None:
            end_visit()
            segment = None
        elif segment is None:
            continue
        elif kind == "tutor_sentence":
            said.append(event["text"])
        elif kind == "board_op" and event["op"]["op"] == "add-shape":
            drawn.append((event["op"]["shape"], event["t"]))
    if segment is not None:
        end_visit()
    return found


def model_markup(trace: list[dict]) -> list[dict]:
    """The markup the model wrote into its speech, such as a tool call written as text.

    Each is a sync risk: a call written as text draws nothing unless the session
    could apply it (``recovered``), and the board then lags the words.
    """
    return [e for e in trace if e["type"] == "model_markup"]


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


@dataclass(frozen=True)
class Interruption:
    """One interruption, timed on the server's clock (seconds since the session started).

    - ``learner_started``: when the learner started speaking, the ``onset`` of the
      ``learner_started_speaking`` event that led to the interruption.
    - ``voice_stopped``: when the tutor's voice stopped, the first
      ``tutor_stopped_speaking`` after that.
    - ``answer_started``: when the answer started, the first
      ``tutor_started_speaking`` after the learner started.
    - ``learner_stopped``: when the learner stopped speaking, the ``end`` of the
      last ``learner_stopped_speaking`` before the answer (a question can hold
      pauses).
    - ``segment``: the segment the interruption cut; ``resumed_segment``: the
      segment current at the last sentence of the tutor's answering turn (up to
      its next ``tutor_stopped_speaking``, or the end of the session).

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


# How much later than an interruption the local voice detection may be sure the learner spoke.
DETECTION = 1.0
# How much later than an interruption the learner's onset may be put. The onset is an
# estimate (when the local detection was sure, minus the speech it needed), and Gemini
# has cut the tutor off a few milliseconds before it.
ONSET_SLACK = 0.1


def interruptions(trace: list[dict]) -> list[Interruption]:
    """Every time the learner cut the tutor off by speaking, with how fast the tutor reacted.

    An interruption is an ``interruption`` event caused by the learner (not by a
    pause). It belongs to the ``learner_started_speaking`` with the latest onset
    before it (or up to :data:`ONSET_SLACK` after it), which may be written up to
    :data:`DETECTION` seconds after it: the
    speech-to-speech service may cut the tutor off before the local voice
    detection is sure the learner speaks.
    """
    segment: str | None = None
    segments: list[str | None] = []  # the segment current at each event
    for event in trace:
        if event["type"] == "segment_started":
            segment = event["segment"]
        elif event["type"] == "segment_ended":
            segment = None
        segments.append(segment)

    def first(kind: str, after: int) -> int | None:
        return next((j for j in range(after + 1, len(trace)) if trace[j]["type"] == kind), None)

    found = []
    for i, event in enumerate(trace):
        if event["type"] != "interruption" or event.get("cause", "learner") != "learner":
            continue
        candidates = [
            j
            for j, e in enumerate(trace)
            if e["type"] == "learner_started_speaking"
            and e["onset"] <= event["t"] + ONSET_SLACK
            and e["t"] <= event["t"] + DETECTION
        ]
        if not candidates:
            continue
        started = max(candidates, key=lambda j: trace[j]["onset"])
        onset = trace[started]["onset"]
        voice_stopped = next(
            (e["t"] for e in trace if e["type"] == "tutor_stopped_speaking" and e["t"] >= onset),
            None,
        )
        # The tutor stopped at the interruption: it next starts speaking to answer.
        answer = first("tutor_started_speaking", started)
        before_answer = range(started + 1, len(trace) if answer is None else answer)
        stops = [j for j in before_answer if trace[j]["type"] == "learner_stopped_speaking"]
        turn_end = None if answer is None else first("tutor_stopped_speaking", answer)
        said = [
            j
            for j in range(len(trace) if answer is None else answer, turn_end or len(trace))
            if trace[j]["type"] == "tutor_sentence"
        ]
        found.append(
            Interruption(
                at=event["t"],
                learner_started=onset,
                voice_stopped=voice_stopped,
                learner_stopped=trace[stops[-1]]["end"] if stops else None,
                answer_started=None if answer is None else trace[answer]["t"],
                segment=segments[i],
                resumed_segment=segments[said[-1]] if said else None,
            )
        )
    return found
