"""``tizzai-check``: check lesson files the way an author must before committing or sharing them.

    uv run tizzai-check lessons/validar-un-juez.yaml        # a public lesson
    uv run tizzai-check --private ~/privadas/mi-leccion.yaml  # a private lesson
    uv run tizzai-check --private-folder                    # where private lessons go

A lesson passes when the session's checker finds no problem, it lists its sources, every
shape, those of each segment's another way included, is named by some sentence (or it
would never be drawn), and no text holds straight
double quotes (they break the tutor's quoted steps; write « »).
``--private`` also refuses a file inside the repository (ADR-0004). The exit status is
0 when every file passes and 1 otherwise.
"""

import argparse
import sys
from pathlib import Path

from tizzai.config import REPO_ROOT, ConfigError, private_lessons_folder
from tizzai.lesson import LessonError, check_lesson, lesson_id, read_lesson_file


def problems_of(path: Path, private: bool = False) -> list[str]:
    """Every problem an author must fix in a lesson file; empty if it passes."""
    try:
        raw = read_lesson_file(path)
    except LessonError as error:
        return error.problems
    problems = check_lesson(raw)
    if not problems:
        problems += _authoring_problems(raw)
    if not raw.get("sources"):
        problems.append("the lesson lists no sources")
    repo = REPO_ROOT.resolve()
    if private and repo in path.resolve().parents:
        problems.append(
            "a private lesson must live outside the repository (ADR-0004); "
            "write it to the folder `tizzai-check --private-folder` prints"
        )
    return problems


def _authoring_problems(raw: dict) -> list[str]:
    """What a session tolerates but an author should not ship. ``raw`` has passed the checker."""
    problems = []
    if '"' in raw["title"] + raw["thread"]:
        problems.append(
            "the lesson's title or thread uses straight double quotes; write « » instead"
        )

    def script(seg: dict) -> list[dict]:
        return seg["script"] + seg["another_way"]["script"]

    def shapes(seg: dict) -> list[dict]:
        return seg["shapes"] + seg["another_way"]["shapes"]

    named = {line["names"] for seg in raw["segments"] for line in script(seg) if "names" in line}
    for seg in raw["segments"]:
        texts = [seg["idea"], seg["check_question"], *seg["hints"]]
        texts += [line["say"] for line in script(seg)] + [s["label"] for s in shapes(seg)]
        if any('"' in text for text in texts):
            problems.append(f"segment {seg['id']!r} uses straight double quotes; write « » instead")
        problems += [
            f"shape {shape['id']!r} is never named, so the tutor never draws it"
            for shape in shapes(seg)
            if shape["id"] not in named
        ]
    return problems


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
