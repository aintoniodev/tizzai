"""Markup the model writes into its speech, and how to take it out.

Gemini Live sometimes writes a tool call as text instead of calling the tool,
such as ``<signal:call>draw_shape{shape_id:juez}</signal:call>``, and its
transcription carries stray tokens such as ``<silent`` or ``<LMDX>``. None of it
is speech the learner should read in the trace or the tutor should find in its
context. Spoken Spanish or English never holds ``<``, ``{`` or a snake_case word,
so those mark where markup starts.

The transcription arrives in chunks that can split a piece of markup anywhere.
:class:`MarkupFilter` holds back a chunk's tail while it may still be the start of
markup, and lets it go at the end of the turn.
"""

import json
import re
from dataclasses import dataclass, field

# A tag, an aside the model thinks aloud, or a call written as text: a snake_case
# name, maybe after "call:", maybe with its arguments in braces.
_MARKUP = re.compile(
    r"<thought>.*?</thought>"
    r"|</?[A-Za-z][^<>]*>"
    r"|(?:\bcall:)?\b[a-z]+(?:_[a-z]+)+\b(?:\{[^{}]*\})?",
    re.DOTALL | re.IGNORECASE,
)
# Markup cut off by the end of the turn: an open thought or tag, or a call.
_UNFINISHED_TAG = re.compile(r"<thought>(?:(?!</thought>).)*\Z|<[^<>]*\Z", re.DOTALL | re.I)
_UNFINISHED_CALL = re.compile(r"(?:\bcall:)?\b\w*_\w*\{[^{}]*\Z")
# Where a chunk's tail may still grow into markup: hold from there.
_MAY_GROW = re.compile(
    r"<thought>(?:(?!</thought>).)*\Z|<[^<>]*\Z|[\w:]*\{[^{}]*\Z|[\w:]*_[\w:]*\Z",
    re.DOTALL | re.IGNORECASE,
)
_CALL = re.compile(r"(?:\bcall:)?\b(?P<name>[a-z]+(?:_[a-z]+)+)\b(?:\{(?P<args>[^{}]*)\})?")


@dataclass
class Filtered:
    """Text with its markup taken out, and each run of markup it held."""

    text: str = ""
    markup: list[str] = field(default_factory=list)


class MarkupFilter:
    """Takes markup out of a stream of transcription chunks, one turn at a time."""

    def __init__(self) -> None:
        self._held = ""

    def feed(self, chunk: str) -> Filtered:
        text = self._held + chunk
        grow = _MAY_GROW.search(text)
        cut = grow.start() if grow else len(text)
        if cut < len(text):
            # Hold the run of markup the tail may belong to, so it is recorded as one.
            runs = _runs(text[:cut], ends_turn=False)
            if runs and not text[runs[-1][1] : cut].strip():
                cut = runs[-1][0]
        self._held = text[cut:]
        return _strip(text[:cut], ends_turn=False)

    def flush(self) -> Filtered:
        """The turn ended: let go of what was held, without its unfinished markup."""
        text, self._held = self._held, ""
        return _strip(text, ends_turn=True)


def _runs(text: str, *, ends_turn: bool) -> list[list[int]]:
    """Where the runs of markup in ``text`` start and end."""
    end = len(text)
    unfinished = None
    if ends_turn:
        unfinished = _UNFINISHED_TAG.search(text) or _UNFINISHED_CALL.search(text)
        end = unfinished.start() if unfinished else end
    pieces = [(m.start(), m.end()) for m in _MARKUP.finditer(text, 0, end)]
    if unfinished:
        pieces.append((unfinished.start(), len(text)))
    # Runs of markup with nothing but spaces between them are one run.
    runs: list[list[int]] = []
    for start, end in pieces:
        if runs and not text[runs[-1][1] : start].strip():
            runs[-1][1] = end
        else:
            runs.append([start, end])
    return runs


def _strip(text: str, *, ends_turn: bool) -> Filtered:
    out = Filtered()
    at = 0
    for start, end in _runs(text, ends_turn=ends_turn):
        out.text += text[at:start]
        out.markup.append(text[start:end])
        at = end
    out.text += text[at:]
    return out


def written_calls(markup: str) -> list[tuple[str, dict]]:
    """The tool calls a run of markup writes out, with their arguments, in order."""
    calls = []
    for call in _CALL.finditer(re.sub(r"</?[A-Za-z][^<>]*>?", " ", markup)):
        calls.append((call["name"], _arguments(call["args"] or "")))
    return calls


def _arguments(text: str) -> dict:
    """Arguments as the model writes them: JSON, or ``key:value`` pairs without quotes."""
    try:
        parsed = json.loads("{" + text + "}")
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    arguments: dict = {}
    for pair in text.split(","):
        key, sep, value = pair.partition(":")
        if not sep:
            continue
        value = value.strip().strip("\"'")
        arguments[key.strip().strip("\"'")] = {"true": True, "false": False}.get(value, value)
    return arguments
