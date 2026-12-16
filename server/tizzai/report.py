"""``tizzai-report``: the quality-bar report on a session's trace, and the owner's labels.

    uv run tizzai-report show                 # the latest session
    uv run tizzai-report show <session>       # a session by name, part of its name, or path

The report checks the quality-bar items that code can verify (see :mod:`tizzai.checks`)
and prints each one with pass or fail and its numbers.
"""

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tizzai.checks import (
    interruptions,
    late_shapes,
    one_check_question_per_segment,
    unsignalled_sentences,
)
from tizzai.config import REPO_ROOT
from tizzai.trace import read_trace

SESSIONS = REPO_ROOT / "sessions"

# The quality bar's goals (spec, user stories 22 and 23).
STOP_GOAL = 0.3
ANSWER_GOAL = 1.0


@dataclass(frozen=True)
class Item:
    """One quality-bar item as a trace shows it.

    ``status`` is ``pass``, ``fail``, ``listen`` (code cannot tell; the owner must
    listen to the session) or ``n/a`` (nothing in the session to measure).
    """

    name: str
    status: str
    summary: str
    details: tuple[str, ...] = field(default=())


def quality_report(trace: list[dict]) -> list[Item]:
    """The quality-bar items that code can verify on a trace, in the README's order."""
    return [
        _sync(trace),
        *_interruption_and_answer(trace),
        _check_questions(trace),
        _hints(trace),
    ]


def _status(ok: bool) -> str:
    return "pass" if ok else "fail"


def _ms(seconds: float) -> str:
    return f"{round(seconds * 1000)} ms"


def _sync(trace: list[dict]) -> Item:
    drawn = sum(1 for e in trace if e["type"] == "board_op" and e["op"]["op"] == "add-shape")
    late = late_shapes(trace)
    unsignalled = unsignalled_sentences(trace)
    details = [f"{x.shape!r} drawn {_ms(x.lag)} after «{x.sentence}» started" for x in late] + [
        f"«{x.sentence}» at {x.started_at:.2f} s names {', '.join(x.shapes)} with no signal"
        for x in unsignalled
    ]
    return Item(
        "Sync",
        _status(not late and not unsignalled),
        f"{len(late)} of {drawn} shapes drawn late, {len(unsignalled)} sentences unsignalled",
        tuple(details),
    )


def _interruption_and_answer(trace: list[dict]) -> list[Item]:
    found = interruptions(trace)
    if not found:
        none = "no interruptions in this session"
        return [Item("Interruption", "n/a", none), Item("Answer", "n/a", none)]

    stops = [i.stop_latency for i in found]
    answers = [i.answer_latency for i in found]
    details = tuple(
        f"at {i.at:.2f} s in {i.segment or 'no segment'}: "
        f"voice stopped {'never' if i.stop_latency is None else 'in ' + _ms(i.stop_latency)}, "
        f"answer {'never' if i.answer_latency is None else 'in ' + _ms(i.answer_latency)}"
        for i in found
    )
    of = f", worst of {len(found)}"

    if None in stops:
        stop = Item("Interruption", "fail", f"the voice never stopped{of}", details)
    else:
        worst = max(stops)
        stop = Item(
            "Interruption",
            _status(worst <= STOP_GOAL),
            f"voice stopped in {_ms(worst)} (goal {_ms(STOP_GOAL)}){of}; "
            "measured from voice detection, which hears speech about 180 ms late",
            details,
        )
    if None in answers:
        answer = Item("Answer", "fail", f"the answer never started{of}")
    else:
        worst = max(answers)
        answer = Item(
            "Answer",
            _status(worst <= ANSWER_GOAL),
            f"answer started {_ms(worst)} after the learner stopped (goal {ANSWER_GOAL:g} s){of}",
        )
    return [stop, answer]


def _check_questions(trace: list[dict]) -> Item:
    visits = sum(1 for e in trace if e["type"] == "segment_started")
    asked = sum(1 for e in trace if e["type"] == "check_question")
    problems = one_check_question_per_segment(trace)
    return Item(
        "Check questions",
        _status(not problems),
        f"{visits} segment visit{'s' * (visits != 1)}, "
        f"{asked} check question{'s' * (asked != 1)} asked",
        tuple(problems),
    )


def _hints(trace: list[dict]) -> Item:
    misses = [i for i, e in enumerate(trace) if e["type"] == "answer_missed"]
    if not misses:
        return Item("Hints", "n/a", "no missed answers in this session")
    hints = sum(1 for e in trace if e["type"] == "hint")
    other = sum(1 for e in trace if e["type"] == "another_way")
    details = []
    for i in misses:
        said = []
        for e in trace[i + 1 :]:
            if e["type"] == "learner_said":
                break
            if e["type"] == "tutor_sentence":
                said.append(f"«{e['text']}»")
        miss = trace[i]
        details.append(
            f"after miss {miss['misses']} in {miss['segment']}, the tutor said: "
            + (" ".join(said) or "nothing")
        )
    return Item(
        "Hints",
        "listen",
        f"{len(misses)} missed answer{'s' * (len(misses) != 1)}: "
        f"{hints} hint{'s' * (hints != 1)}, {other} another way; "
        "whether the tutor gave the answer away needs the owner's ear",
        tuple(details),
    )


def render(name: str, trace: list[dict]) -> str:
    """The report as the terminal shows it."""
    started = next((e for e in trace if e["type"] == "session_started"), {})
    length = trace[-1]["t"] if trace else 0.0
    lines = [
        f"Session {name}",
        f"lesson {started.get('lesson', '?')}, model {started.get('model', '?')}, {length:.1f} s",
        "",
    ]
    refused = next((e for e in trace if e["type"] == "session_refused"), None)
    if refused:
        lines.append("The lesson was refused before the session started:")
        lines += [f"  - {p}" for p in refused["problems"]]
        return "\n".join(lines)
    for item in quality_report(trace):
        lines.append(f"{item.status.upper():<7} {item.name:<16} {item.summary}")
        lines += [f"{'':<10}{d}" for d in item.details]
    lines += ["", "Not checked by code: narrative thread, annotations, cost."]
    return "\n".join(lines)


class ReportError(Exception):
    pass


def sessions_in(folder: Path) -> list[Path]:
    """The traces in a folder, oldest first (their names start with the UTC time)."""
    return sorted(folder.glob("*.jsonl")) if folder.is_dir() else []


def find_session(folder: Path, ref: str | None) -> Path:
    """The trace a name, part of a name or path refers to; the latest when ``ref`` is None."""
    if ref is not None and Path(ref).is_file():
        return Path(ref)
    traces = sessions_in(folder)
    if ref is None:
        if not traces:
            raise ReportError(f"no sessions in {folder}")
        return traces[-1]
    exact = [p for p in traces if p.stem == ref]
    matches = exact or [p for p in traces if ref in p.stem]
    if not matches:
        raise ReportError(f"no session matches {ref!r} in {folder}")
    if len(matches) > 1:
        names = "".join(f"\n  {p.stem}" for p in matches)
        raise ReportError(f"{len(matches)} sessions match {ref!r}; say which:{names}")
    return matches[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tizzai-report", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--sessions", type=Path, default=SESSIONS, help="the folder of traces (default: sessions/)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="the quality-bar report on one session")
    show.add_argument("session", nargs="?", help="name, part of a name, or path (default: latest)")
    args = parser.parse_args(argv)

    try:
        path = find_session(args.sessions, args.session)
    except ReportError as error:
        print(f"tizzai-report: {error}", file=sys.stderr)
        return 1
    print(render(path.stem, read_trace(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
