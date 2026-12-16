"""``tizzai-check``: check lesson files the way an author must before committing or sharing them.

    uv run tizzai-check lessons/validar-un-juez.yaml        # a public lesson
    uv run tizzai-check --private ~/privadas/mi-leccion.yaml  # a private lesson
    uv run tizzai-check --private-folder                    # where private lessons go

A lesson passes when the session's checker finds no problem, it lists its sources, every
shape, those of each segment's another way included, is named by some sentence (or it
would never be drawn), and no text holds straight
double quotes (they break the tutor's quoted steps; write « »).
``--private`` also refuses a file inside the repository (ADR-0004).

Cited quotes (#12): every quote a sentence ``cites``, in a segment or in its another way,
must appear in its source's ``file``, read from the private lessons folder
(``TIZZAI_PRIVATE_LESSONS``); see :mod:`tizzai.quotes` for how typography is set aside. A
source file must lie inside that folder and must not lead back into the repository. When
the sources have files, every segment cites at least one quote. A lesson in the repository
quotes nothing: public lessons stay in our own words.

The exit status is 0 when every file passes and 1 otherwise.
"""

import argparse
import sys
from pathlib import Path

from tizzai.config import REPO_ROOT, ConfigError, private_lessons_folder
from tizzai.lesson import LessonError, check_lesson, lesson_id, read_lesson_file
from tizzai.quotes import appears_in


def problems_of(path: Path, private: bool = False) -> list[str]:
    """Every problem an author must fix in a lesson file; empty if it passes."""
    try:
        raw = read_lesson_file(path)
    except LessonError as error:
        return error.problems
    problems = check_lesson(raw)
    if not problems:
        problems += _authoring_problems(raw)
        problems += _quote_problems(path, raw)
    if not raw.get("sources"):
        problems.append("the lesson lists no sources")
    repo = REPO_ROOT.resolve()
    if private and repo in path.resolve().parents:
        problems.append(
            "a private lesson must live outside the repository (ADR-0004); "
            "write it to the folder `tizzai-check --private-folder` prints"
        )
    return problems


def _script(seg: dict) -> list[dict]:
    """A segment's sentences, those of its another way included."""
    return seg["script"] + seg["another_way"]["script"]


def _authoring_problems(raw: dict) -> list[str]:
    """What a session tolerates but an author should not ship. ``raw`` has passed the checker."""
    problems = []
    if '"' in raw["title"] + raw["thread"]:
        problems.append(
            "the lesson's title or thread uses straight double quotes; write « » instead"
        )

    def shapes(seg: dict) -> list[dict]:
        return seg["shapes"] + seg["another_way"]["shapes"]

    named = {line["names"] for seg in raw["segments"] for line in _script(seg) if "names" in line}
    for seg in raw["segments"]:
        texts = [seg["idea"], seg["check_question"], *seg["hints"]]
        texts += [line["say"] for line in _script(seg)] + [s["label"] for s in shapes(seg)]
        if any('"' in text for text in texts):
            problems.append(f"segment {seg['id']!r} uses straight double quotes; write « » instead")
        problems += [
            f"shape {shape['id']!r} is never named, so the tutor never draws it"
            for shape in shapes(seg)
            if shape["id"] not in named
        ]
    return problems


def _quote_problems(path: Path, raw: dict) -> list[str]:
    """Every cited quote that cannot be found in its source's file, in the private folder."""
    cites = [
        (seg["id"], cite)
        for seg in raw["segments"]
        for line in _script(seg)
        for cite in line.get("cites") or ()
    ]
    has_files = any(source.get("file") for source in raw.get("sources") or ())
    if not cites and not has_files:
        return []
    if REPO_ROOT.resolve() in path.resolve().parents:
        return [
            "a lesson in the repository quotes its sources; quotes belong only in private "
            "lessons, and public ones stay in our own words (ADR-0004)"
        ]
    cited = {segment for segment, _ in cites}
    problems = [
        f"segment {seg['id']!r} cites no quote, though the lesson's sources have files; "
        "back its claims with quotes"
        for seg in raw["segments"]
        if has_files and seg["id"] not in cited
    ]
    if not cites:
        return problems
    try:
        folder = private_lessons_folder()
    except ConfigError:
        return problems + [
            "the lesson quotes its sources, but TIZZAI_PRIVATE_LESSONS is not set, so the "
            "quotes cannot be checked"
        ]
    sources = {s["id"]: s for s in raw["sources"] if "id" in s}
    texts: dict[str, str | None] = {}
    for segment, cite in cites:
        source = sources[cite["source"]]
        if source["id"] not in texts:
            text, problem = _source_text(folder, source)
            texts[source["id"]] = text
            problems += [problem] if problem else []
        text = texts[source["id"]]
        if text is not None and not appears_in(cite["quote"], text):
            problems.append(
                f"segment {segment!r} quotes «{cite['quote'].strip()}», which is not "
                f"in source {source['id']!r} ({source['file']})"
            )
    return problems


def _source_text(folder: Path, source: dict) -> tuple[str | None, str | None]:
    """A quoted source's text from the private folder, or the problem that stops reading it."""
    name = source["id"]
    file = source.get("file")
    if file is None:
        return None, f"source {name!r} is quoted but has no file to check the quotes against"
    if Path(file).is_absolute() or ".." in Path(file).parts:
        return None, (
            f"source {name!r} names file {file}; source files must lie inside the private "
            "lessons folder (ADR-0004)"
        )
    path = folder / file
    resolved = path.resolve()  # follows links, so none can lead back into the repository
    repo = REPO_ROOT.resolve()
    if resolved == repo or repo in resolved.parents:
        return None, (
            f"source {name!r} leads into the repository; source files must lie outside it "
            "(ADR-0004)"
        )
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, f"source {name!r} has no file {file} in the private lessons folder"
    except (OSError, UnicodeDecodeError) as error:
        return None, f"source {name!r} cannot be read as UTF-8 text ({file}): {error}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tizzai-check", description=__doc__.split("\n\n")[0])
    parser.add_argument("lessons", nargs="*", type=Path, help="lesson files (.yaml)")
    parser.add_argument("--private", action="store_true", help="the lessons are private")
    parser.add_argument(
        "--private-folder", action="store_true", help="print the private lessons folder and stop"
    )
    args = parser.parse_args(argv)

    if args.private_folder:
        try:
            print(private_lessons_folder())
        except ConfigError as error:
            print(f"tizzai-check: {error}", file=sys.stderr)
            return 1
        return 0
    if not args.lessons:
        parser.error("name at least one lesson file")

    failed = False
    for path in args.lessons:
        if problems := problems_of(path, private=args.private):
            failed = True
            print(f"broken {lesson_id(path)}:")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"ok {lesson_id(path)} ({path})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
