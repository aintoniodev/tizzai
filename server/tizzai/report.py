"""``tizzai-report``: the quality-bar report on a session's trace, and the owner's labels.

    uv run tizzai-report show                 # the latest session
    uv run tizzai-report show <session>       # a session by name, part of its name, or path
    uv run tizzai-report label <session> pass
    uv run tizzai-report label <session> fail --item sync --note "drew the judge late"
    uv run tizzai-report list                 # every session, with its label
    uv run tizzai-report summary              # the labelled sessions' failure modes

The report checks the quality-bar items that code can verify (see :mod:`tizzai.checks`)
and prints each one with pass or fail and its numbers. Hints instead of answers is
marked ``listen``: the trace shows each missed answer and the hint the server gave,
but not what the right answer sounds like, so whether the tutor gave it away needs
the owner's ear; the report prints what the tutor said after each miss.

A label is the owner's verdict on a session: pass, or fail with the quality-bar item
that went wrong first and a note on what happened. It is stored next to the trace as
``<session>.label.json``, under ``sessions/``, which the repository does not track.
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from tizzai.checks import (
    interruptions,
    late_shapes,
    model_markup,
    one_check_question_per_segment,
    unnamed_shapes,
    unsignalled_sentences,
)
from tizzai.config import REPO_ROOT
from tizzai.markup import written_calls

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
    summary = f"{len(late)} of {drawn} shapes drawn late, {len(unsignalled)} sentences unsignalled"
    unnamed = unnamed_shapes(trace)
    if unnamed:
        summary += f", {_plural(len(unnamed), 'shape')} never named (a sentence skipped?)"
        details += [
            f"{x.shape!r} drawn at {x.drawn_at:.2f} s in {x.segment}, never named" for x in unnamed
        ]
    # Markup is a sync risk; a call written out that the session could not apply is a miss.
    markup = model_markup(trace)
    lost = [m for m in markup if written_calls(m["text"]) and not m.get("recovered")]
    if markup:
        summary += f", {_plural(len(markup), 'piece')} of model markup, {len(lost)} "
        summary += f"call{'s' * (len(lost) != 1)} written out and lost"
        details += [f"{m['text']} at {m['t']:.2f} s{_applied(m)}" for m in markup]
    return Item(
        "Sync",
        _status(not late and not unsignalled and not lost and not unnamed),
        summary,
        tuple(details),
    )


def _applied(markup: dict) -> str:
    if markup.get("recovered"):
        return ": applied"
    return ": not applied" if written_calls(markup["text"]) else ""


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
    of = f", worst of {_plural(len(found), 'interruption')}"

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


def render(name: str, trace: list[dict], label: dict | None = None) -> str:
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
    else:
        for item in quality_report(trace):
            lines.append(f"{item.status.upper():<7} {item.name:<16} {item.summary}")
            lines += [f"{'':<10}{d}" for d in item.details]
        lines += ["", "Not checked by code: narrative thread, annotations, cost."]
    if label is None:
        lines.append(f"Label: none yet (tizzai-report label {name} pass|fail)")
    else:
        lines.append(f"Label: {describe_label(label)}")
    return "\n".join(lines)


def read_trace(path: Path) -> list[dict]:
    # tizzai.trace imports Pipecat, which logs a banner as it loads: import it only once
    # main has quieted the log.
    from tizzai.trace import read_trace

    return read_trace(path)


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


# What a fail label's note can be about: the quality bar's items, or something else.
QUALITY_BAR = (
    "narrative-thread",
    "sync",
    "interruption",
    "answer",
    "segments",
    "annotations",
    "cost",
    "other",
)


def label_path(trace: Path) -> Path:
    """Where a session's label lives: next to its trace, so it stays on the machine too."""
    return trace.with_name(f"{trace.stem}.label.json")


def read_label(trace: Path) -> dict | None:
    path = label_path(trace)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_label(trace: Path, verdict: str, item: str | None, note: str | None) -> dict:
    """Label a session pass or fail; a fail names the item and the first thing that went wrong."""
    if verdict == "fail" and not item:
        raise ReportError(f"a fail label needs --item, one of: {', '.join(QUALITY_BAR)}")
    if verdict == "fail" and not (note and note.strip()):
        raise ReportError("a fail label needs --note: the first thing that went wrong")
    label = {
        "verdict": verdict,
        "item": item if verdict == "fail" else None,
        "note": note.strip() if note else None,
        "labelled_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    label_path(trace).write_text(json.dumps(label, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return label


def describe_label(label: dict | None) -> str:
    if label is None:
        return "unlabelled"
    parts = [label["verdict"]]
    if label.get("item"):
        parts.append(f"{label['item']}: {label['note']}")
    elif label.get("note"):
        parts.append(label["note"])
    return ", ".join(parts)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


UNREADABLE = "unreadable"


def _label_or_unreadable(trace: Path) -> dict | str | None:
    """A session's label, or ``UNREADABLE`` if its file cannot be read."""
    try:
        label = read_label(trace)
    except (OSError, ValueError):
        return UNREADABLE
    return label if label is None or isinstance(label, dict) and "verdict" in label else UNREADABLE


def _checks(trace: Path) -> str:
    """How a session's trace fares on the automatic checks, in a few words."""
    try:
        events = read_trace(trace)
        if any(e.get("type") == "session_refused" for e in events):
            return "refused"
        failed = sum(1 for item in quality_report(events) if item.status == "fail")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return UNREADABLE
    return f"{_plural(failed, 'check')} fail" if failed else "checks ok"


def render_list(traces: list[Path]) -> str:
    """One line per session: its name, its label, and how many automatic checks it fails.

    A session whose trace or label cannot be read says so, and the list goes on.
    """
    if not traces:
        return "No sessions yet."
    width = max(len(p.stem) for p in traces)
    lines = []
    for path in traces:
        label = _label_or_unreadable(path)
        checks = _checks(path)
        if isinstance(label, dict):
            verdict, note = label["verdict"], describe_label(label).partition(", ")[2]
        else:
            verdict, note = label or "unlabelled", ""
        lines.append(f"{path.stem:<{width}}  {verdict:<10}  {checks:<13}  {note}".rstrip())
    return "\n".join(lines)


def render_summary(traces: list[Path]) -> str:
    """Across the labelled sessions, the fail notes grouped by what failed, most frequent first."""
    labels = [(p, _label_or_unreadable(p)) for p in traces]
    labelled = [(p, label) for p, label in labels if isinstance(label, dict)]
    broken = [p.stem for p, label in labels if label == UNREADABLE]
    unlabelled = f"{_plural(len(traces) - len(labelled) - len(broken), 'session')} unlabelled."
    if broken:
        unlabelled += f" {_plural(len(broken), 'label')} unreadable: {', '.join(broken)}."
    if not labelled:
        return f"No labelled sessions yet. {unlabelled}"
    failed = [(p, label) for p, label in labelled if label["verdict"] == "fail"]
    lines = [
        f"{_plural(len(labelled), 'labelled session')}: "
        f"{len(labelled) - len(failed)} pass, {len(failed)} fail. {unlabelled}",
    ]
    modes: dict[str, list[str]] = {}
    for path, label in failed:
        modes.setdefault(label["item"], []).append(f"{path.stem}: {label['note']}")
    if modes:
        lines += ["", "Failure modes, most frequent first:"]
        for item, notes in sorted(modes.items(), key=lambda m: -len(m[1])):
            lines.append(f"  {item} ({_plural(len(notes), 'session')})")
            lines += [f"    {note}" for note in notes]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tizzai-report", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--sessions", type=Path, default=SESSIONS, help="the folder of traces (default: sessions/)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="the quality-bar report on one session")
    show.add_argument("session", nargs="?", help="name, part of a name, or path (default: latest)")
    label = commands.add_parser("label", help="label a session pass or fail")
    label.add_argument("session", help="name, part of a name, or path")
    label.add_argument("verdict", choices=("pass", "fail"))
    label.add_argument("--item", choices=QUALITY_BAR, help="what failed (needed for fail)")
    label.add_argument("--note", help="the first thing that went wrong (needed for fail)")
    commands.add_parser("list", help="every session, with its label")
    commands.add_parser("summary", help="the labelled sessions' failure modes")
    args = parser.parse_args(argv)
    # Keep the terminal for the report: Pipecat logs a banner when the trace reader loads it.
    logger.remove()
    logger.add(sys.stderr, level="WARNING")

    try:
        if args.command == "list":
            print(render_list(sessions_in(args.sessions)))
            return 0
        if args.command == "summary":
            print(render_summary(sessions_in(args.sessions)))
            return 0
        path = find_session(args.sessions, args.session)
        if args.command == "label":
            written = write_label(path, args.verdict, args.item, args.note)
            print(f"{path.stem}: {describe_label(written)}")
        else:
            try:
                events, label = read_trace(path), read_label(path)
            except ValueError as error:
                raise ReportError(f"cannot read {path.stem}: {error}") from error
            print(render(path.stem, events, label))
    except ReportError as error:
        print(f"tizzai-report: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
