"""The lesson catalog: every lesson a session can give, public and private (ADR-0004).

Public lessons are the ``*.yaml`` files in the repository's ``lessons/`` folder.
Private lessons are the ``*.yaml`` files in a folder outside the repository, named
in the configuration. A lesson's id is its file name, and ids are unique: a private
lesson cannot take the id of a public one.
"""

from dataclasses import dataclass, field
from pathlib import Path

from tizzai.lesson import LessonError, check_lesson, lesson_id, read_lesson_file


@dataclass(frozen=True)
class LessonEntry:
    """A lesson as the picker shows it. A lesson with problems is listed but cannot be given."""

    id: str
    title: str
    private: bool
    path: Path = field(repr=False)
    problems: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "private": self.private,
            "problems": self.problems,
        }


class LessonCatalog:
    def __init__(self, public: Path, private: Path | None) -> None:
        self._folders = [(Path(public), False)] + ([(Path(private), True)] if private else [])

    def entries(self) -> list[LessonEntry]:
        """Every lesson, public first, each folder in file-name order; read afresh on each call."""
        entries: list[LessonEntry] = []
        seen: set[str] = set()
        for folder, private in self._folders:
            for path in sorted(folder.glob("*.yaml")):
                entry = _entry(path, private)
                if entry.id in seen:
                    entry.problems.insert(0, f"a public lesson already has the id {entry.id!r}")
                seen.add(entry.id)
                entries.append(entry)
        return entries

    def path(self, lesson: str) -> Path:
        """The file of a lesson, by id; the first one listed wins."""
        for entry in self.entries():
            if entry.id == lesson:
                return entry.path
        raise LessonError(lesson, [f"there is no lesson {lesson!r}"])


def _entry(path: Path, private: bool) -> LessonEntry:
    try:
        raw = read_lesson_file(path)
    except LessonError as error:
        return LessonEntry(lesson_id(path), lesson_id(path), private, path, error.problems)
    title = raw.get("title")
    title = title.strip() if isinstance(title, str) and title.strip() else lesson_id(path)
    return LessonEntry(lesson_id(path), title, private, path, check_lesson(raw))
