"""The lesson catalog: every lesson a session can give, public and private (ADR-0004).

Public lessons are the ``*.yaml`` files in the repository's ``lessons/`` folder.
Private lessons are the ``*.yaml`` files in a folder outside the repository, named
in the configuration. A lesson's id is its file name, and ids are unique: a private
lesson cannot take the id of a public one.

A lesson whose cited quote is not in its source, or whose source file is missing from
this machine, is listed with that problem, as ``tizzai-check`` and a session see it
(:func:`tizzai.quotes.quote_problems`). The catalog remembers each lesson's quote problems
until the lesson file, the private folder or a source file it names changes.
"""

from dataclasses import dataclass, field
from pathlib import Path

from tizzai.config import ConfigError, private_lessons_folder
from tizzai.lesson import LessonError, check_lesson, lesson_id, read_lesson_file
from tizzai.quotes import quote_problems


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
        self._quotes: dict[Path, tuple[tuple, list[str]]] = {}  # by lesson file: stamp, problems

    def entries(self) -> list[LessonEntry]:
        """Every lesson, public first, each folder in file-name order; read afresh on each call."""
        entries: list[LessonEntry] = []
        seen: set[str] = set()
        for folder, private in self._folders:
            for path in sorted(folder.glob("*.yaml")):
                entry = self._entry(path, private)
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

    def _entry(self, path: Path, private: bool) -> LessonEntry:
        try:
            raw = read_lesson_file(path)
        except LessonError as error:
            return LessonEntry(lesson_id(path), lesson_id(path), private, path, error.problems)
        title = raw.get("title")
        title = title.strip() if isinstance(title, str) and title.strip() else lesson_id(path)
        problems = check_lesson(raw) or self._quote_problems(path, raw)
        return LessonEntry(lesson_id(path), title, private, path, problems)

    def _quote_problems(self, path: Path, raw: dict) -> list[str]:
        """The lesson's quote problems, read again only when a file they come from changed."""
        stamp = _quote_stamp(path, raw)
        cached = self._quotes.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, quote_problems(path, raw))
            self._quotes[path] = cached
        return list(cached[1])


def _quote_stamp(path: Path, raw: dict) -> tuple:
    """What a lesson's quote problems depend on: its file, the private folder, its sources'."""
    try:
        folder = private_lessons_folder()
    except ConfigError as error:
        folder = str(error)
    files = [source.get("file") for source in raw.get("sources") or () if source.get("file")]
    sources = (
        [(file, _file_stamp(folder / file)) for file in files] if isinstance(folder, Path) else []
    )
    return _file_stamp(path), folder, tuple(sources)


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except (OSError, ValueError):
        return None
    return stat.st_mtime_ns, stat.st_size
