"""The lesson model: a lesson is one readable file prepared before any session (ADR-0003).

This is the walking-skeleton subset. Ticket #4 owns the full format, the checker
and private lessons read from outside the repository (ADR-0004).
"""

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Shape:
    """A shape a segment draws: its id, kind, label and rough position on the board."""

    id: str
    kind: str
    label: str
    x: float
    y: float


@dataclass(frozen=True)
class Line:
    """One sentence of a segment, and the shape it names, if any."""

    say: str
    names: str | None = None


@dataclass(frozen=True)
class Segment:
    """One idea of a lesson: what the tutor says and what it draws while saying it."""

    id: str
    idea: str
    shapes: tuple[Shape, ...]
    script: tuple[Line, ...]

    def shape(self, shape_id: str) -> Shape | None:
        return next((s for s in self.shapes if s.id == shape_id), None)


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    language: str
    thread: str
    segments: tuple[Segment, ...]

    def shape(self, shape_id: str) -> Shape | None:
        for segment in self.segments:
            if found := segment.shape(shape_id):
                return found
        return None


def load_lesson(path: Path | str) -> Lesson:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return Lesson(
        id=raw["id"],
        title=raw["title"],
        language=raw["language"],
        thread=raw["thread"],
        segments=tuple(
            Segment(
                id=seg["id"],
                idea=seg["idea"],
                shapes=tuple(Shape(**shape) for shape in seg["shapes"]),
                script=tuple(Line(**line) for line in seg["script"]),
            )
            for seg in raw["segments"]
        ),
    )
