"""The lesson model: a lesson is one readable file prepared before any session (ADR-0003).

A lesson file is YAML. Its id is its file name without ``.yaml``::

    title: Un juez en dos trazos          # shown in the lesson picker
    language: es                          # one of LANGUAGES
    thread: Un juez LLM lee la respuesta…  # the narrative thread, in one sentence;
                                          #   the tutor opens the session with it
    segments:                             # in order; each one carries one idea
      - id: respuesta-y-juez
        idea: Un juez LLM evalúa …        # the idea, in one sentence
        shapes:                           # what this segment draws (at least one)
          - {id: juez, kind: ellipse, label: Juez, x: 460, y: 160}
        script:                           # what the tutor says, in order
          - say: Luego, un juez lee …
            names: juez                   # optional: the shape this sentence names;
                                          #   drawn just before the sentence
            cites:                        # optional, private lessons only: the verbatim
              - source: libro             #   quotes that back this sentence's claim;
                quote: …                  #   `tizzai-check` finds each one in the
                where: capítulo 3         #   source's file (where is optional)
        check_question: Con tus palabras, …  # closes the segment
        hints:                            # given instead of the answer (at least one)
          - Piensa en …
        another_way:                      # the idea explained another way, with a new
          shapes:                         #   drawing, after the second missed answer
            - {id: sello, kind: rectangle, label: Sello, x: 460, y: 400}
          script:
            - say: Imagina que el juez pone un sello …
              names: sello
    sources:                              # what the lesson is based on (optional here;
      - title: Evals for AI Engineers     #   `tizzai-check` requires at least one)
        author: Shreya Shankar y Hamel Husain   # optional
        url: https://…                    # optional
        id: libro                         # optional; needed to be cited
        file: fuentes/libro.txt           # optional, private lessons only: the source's
                                          #   UTF-8 text, relative to the private folder

:func:`load_lesson` checks the file and refuses a broken lesson with every problem
it found, so a broken lesson never reaches a session. Shape ids are unique across
the lesson; a sentence may name a shape of its own segment or of an earlier one.
The shapes of a segment's ``another_way`` belong to that segment too: its main
script may not name them, since they are drawn only after a second miss. A
citation, on a line of the script or of the another way, must name a listed source;
whether its quote is really in that source is checked by ``tizzai-check``
(:mod:`tizzai.check`), which reads the private source files. The tutor is never given
the quotes.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

LANGUAGES = ("es", "en")
SHAPE_KINDS = ("rectangle", "ellipse", "diamond")

_LESSON_FIELDS = ("title", "language", "thread", "segments", "sources")
_SEGMENT_FIELDS = ("id", "idea", "shapes", "script", "check_question", "hints", "another_way")
_ANOTHER_WAY_FIELDS = ("shapes", "script")
_SHAPE_FIELDS = ("id", "kind", "label", "x", "y")
_LINE_FIELDS = ("say", "names", "cites")
_CITE_FIELDS = ("source", "quote", "where")
_SOURCE_FIELDS = ("id", "title", "author", "url", "file")


class LessonError(Exception):
    """A lesson that cannot be given: its file is missing, unreadable or broken."""

    def __init__(self, lesson: str, problems: list[str]) -> None:
        super().__init__(f"lesson {lesson!r} is broken: " + "; ".join(problems))
        self.lesson = lesson
        self.problems = problems


@dataclass(frozen=True)
class Shape:
    """A shape a segment draws: its id, kind, label and rough position on the board."""

    id: str
    kind: str
    label: str
    x: float
    y: float


@dataclass(frozen=True)
class Cite:
    """A verbatim quote from a source that backs a sentence's claim (private lessons only)."""

    source: str
    quote: str
    where: str | None = None


@dataclass(frozen=True)
class Line:
    """One sentence of a segment, the shape it names, if any, and the quotes that back it."""

    say: str
    names: str | None = None
    cites: tuple[Cite, ...] = ()


@dataclass(frozen=True)
class AnotherWay:
    """The segment's idea explained another way, with a new drawing, for a learner stuck on it."""

    shapes: tuple[Shape, ...]
    script: tuple[Line, ...]


@dataclass(frozen=True)
class Segment:
    """One idea of a lesson: what the tutor says, what it draws, and the check question."""

    id: str
    idea: str
    shapes: tuple[Shape, ...]
    script: tuple[Line, ...]
    check_question: str
    hints: tuple[str, ...]
    another_way: AnotherWay

    def shape(self, shape_id: str) -> Shape | None:
        """One of the segment's shapes, its another-way shapes included."""
        shapes = self.shapes + self.another_way.shapes
        return next((s for s in shapes if s.id == shape_id), None)


@dataclass(frozen=True)
class Source:
    """A work a lesson is based on; the lesson explains it in its own words, never copies it."""

    title: str
    author: str | None = None
    url: str | None = None
    id: str | None = None
    file: str | None = None


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    language: str
    thread: str
    segments: tuple[Segment, ...]
    sources: tuple[Source, ...] = ()

    def shape(self, shape_id: str) -> Shape | None:
        for segment in self.segments:
            if found := segment.shape(shape_id):
                return found
        return None

    def segment_of(self, shape_id: str) -> Segment | None:
        """The segment that defines a shape."""
        return next((s for s in self.segments if s.shape(shape_id)), None)


def lesson_id(path: Path | str) -> str:
    return Path(path).stem


def read_lesson_file(path: Path | str) -> dict:
    """The raw contents of a lesson file; raises :class:`LessonError` if it is not readable YAML."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise LessonError(lesson_id(path), [f"cannot read {path}: {error.strerror}"]) from error
    except yaml.YAMLError as error:
        raise LessonError(lesson_id(path), [f"not valid YAML: {error}"]) from error
    if not isinstance(raw, dict):
        raise LessonError(lesson_id(path), ["a lesson file must be a mapping of fields"])
    return raw


def load_lesson(path: Path | str) -> Lesson:
    """Read and check a lesson file; raise :class:`LessonError` listing every problem found."""
    raw = read_lesson_file(path)
    if problems := check_lesson(raw):
        raise LessonError(lesson_id(path), problems)
    return Lesson(
        id=lesson_id(path),
        title=raw["title"].strip(),
        language=raw["language"],
        thread=raw["thread"].strip(),
        segments=tuple(
            Segment(
                id=seg["id"],
                idea=seg["idea"].strip(),
                shapes=_shapes(seg["shapes"]),
                script=_script(seg["script"]),
                check_question=seg["check_question"].strip(),
                hints=tuple(hint.strip() for hint in seg["hints"]),
                another_way=AnotherWay(
                    shapes=_shapes(seg["another_way"]["shapes"]),
                    script=_script(seg["another_way"]["script"]),
                ),
            )
            for seg in raw["segments"]
        ),
        sources=tuple(Source(**source) for source in raw.get("sources") or ()),
    )


def _shapes(raw: list) -> tuple[Shape, ...]:
    return tuple(Shape(**shape) for shape in raw)


def _script(raw: list) -> tuple[Line, ...]:
    return tuple(
        Line(
            say=line["say"].strip(),
            names=line.get("names"),
            cites=tuple(Cite(**cite) for cite in line.get("cites") or ()),
        )
        for line in raw
    )


def check_lesson(raw: dict) -> list[str]:
    """Every problem in a lesson's raw contents, in the order they appear; empty if none."""
    problems = _unknown_fields(raw, _LESSON_FIELDS, "the lesson")
    if not _text(raw.get("title")):
        problems.append("the lesson has no title")
    language = raw.get("language")
    if language not in LANGUAGES:
        problems.append(f"unknown language {language!r}; use one of: {', '.join(LANGUAGES)}")
    thread = raw.get("thread")
    if not _text(thread):
        problems.append("the lesson has no narrative thread")
    elif _sentences(thread) != 1:
        problems.append("the narrative thread must be one sentence")

    problems += _check_sources(raw.get("sources"))
    source_ids = _source_ids(raw.get("sources"))

    segments = raw.get("segments")
    if not isinstance(segments, list) or not segments:
        problems.append("the lesson has no segments")
        return problems

    segment_ids: set[str] = set()
    defined: set[str] = set()  # shapes defined so far, in this segment or earlier ones
    for index, seg in enumerate(segments, start=1):
        if not isinstance(seg, dict):
            problems.append(f"segment {index} must be a mapping of fields")
            continue
        name = f"segment {seg['id']!r}" if _text(seg.get("id")) else f"segment {index}"
        if not _text(seg.get("id")):
            problems.append(f"{name} has no id")
        elif seg["id"] in segment_ids:
            problems.append(f"segment id {seg['id']!r} is used twice")
        else:
            segment_ids.add(seg["id"])
        problems += _unknown_fields(seg, _SEGMENT_FIELDS, name)

        idea = seg.get("idea")
        if not _text(idea):
            problems.append(f"{name} has no idea")
        elif _sentences(idea) != 1:
            problems.append(f"{name} must state its idea in one sentence")

        problems += _check_drawing(seg, name, defined, source_ids)

        if not _text(seg.get("check_question")):
            problems.append(f"{name} has no check question")
        hints = seg.get("hints")
        if not isinstance(hints, list) or not hints or not all(_text(h) for h in hints):
            problems.append(f"{name} has no hints")

        another_way = seg.get("another_way")
        if not isinstance(another_way, dict):
            problems.append(f"{name} has no another_way to explain its idea again")
        else:
            where = f"the another_way of {name}"
            problems += _unknown_fields(another_way, _ANOTHER_WAY_FIELDS, where)
            problems += _check_drawing(another_way, where, defined, source_ids)
    return problems


def _check_drawing(raw: dict, name: str, defined: set[str], source_ids: set[str]) -> list[str]:
    """The problems in what a segment, or its another way, draws and says."""
    problems = []
    shapes = raw.get("shapes")
    if not isinstance(shapes, list) or not shapes:
        problems.append(f"{name} draws no shape")
        shapes = []
    for shape in shapes:
        problems += _check_shape(shape, name, defined)

    script = raw.get("script")
    if not isinstance(script, list) or not script:
        problems.append(f"{name} has no script")
        script = []
    for line in script:
        if not isinstance(line, dict) or not _text(line.get("say")):
            problems.append(f"{name} has a script line with nothing to say")
            continue
        problems += _unknown_fields(line, _LINE_FIELDS, f"a script line of {name}")
        names = line.get("names")
        if names is not None and (not isinstance(names, str) or names not in defined):
            problems.append(f"{name} names shape {names!r}, which is not defined")
        problems += _check_cites(line.get("cites"), name, source_ids)
    return problems


def _check_cites(cites, segment: str, source_ids: set[str]) -> list[str]:
    if cites is None:
        return []
    if not isinstance(cites, list) or not all(isinstance(c, dict) for c in cites):
        return [f"{segment} has a sentence whose cites is not a list of quotes, each with a source"]
    problems = []
    for cite in cites:
        problems += _unknown_fields(cite, _CITE_FIELDS, f"a citation in {segment}")
        source = cite.get("source")
        if not isinstance(source, str) or source not in source_ids:
            problems.append(f"{segment} cites source {source!r}, which the lesson does not list")
        if not _text(cite.get("quote")):
            problems.append(f"{segment} cites source {source!r} with no quote")
        if "where" in cite and not _text(cite["where"]):
            problems.append(f"{segment} cites source {source!r} and needs text for where")
    return problems


def _source_ids(sources) -> set[str]:
    if not isinstance(sources, list):
        return set()
    return {s["id"] for s in sources if isinstance(s, dict) and _text(s.get("id"))}


def _check_sources(sources) -> list[str]:
    if sources is None:
        return []
    if not isinstance(sources, list) or not all(isinstance(s, dict) for s in sources):
        return ["sources must be a list of sources, each with a title"]
    problems = []
    ids: set[str] = set()
    for index, source in enumerate(sources, start=1):
        problems += _unknown_fields(source, _SOURCE_FIELDS, f"source {index}")
        if not _text(source.get("title")):
            problems.append(f"source {index} has no title")
        if _text(source.get("id")):
            if source["id"] in ids:
                problems.append(f"source id {source['id']!r} is used twice")
            ids.add(source["id"])
        for field in ("id", "author", "url", "file"):
            if field in source and not _text(source[field]):
                problems.append(f"source {index} needs text for {field}")
    return problems


def _check_shape(shape, segment: str, defined: set[str]) -> list[str]:
    if not isinstance(shape, dict) or not _text(shape.get("id")):
        return [f"{segment} has a shape with no id"]
    name = f"shape {shape['id']!r}"
    problems = _unknown_fields(shape, _SHAPE_FIELDS, name)
    if shape["id"] in defined:
        problems.append(f"shape id {shape['id']!r} is defined twice")
    defined.add(shape["id"])
    if shape.get("kind") not in SHAPE_KINDS:
        problems.append(
            f"{name} has unknown kind {shape.get('kind')!r}; use one of: {', '.join(SHAPE_KINDS)}"
        )
    if not _text(shape.get("label")):
        problems.append(f"{name} has no label")
    for axis in ("x", "y"):
        value = shape.get(axis)
        if isinstance(value, bool) or not isinstance(value, int | float):
            problems.append(f"{name} needs a number for {axis}")
    return problems


def _unknown_fields(mapping: dict, known: tuple[str, ...], name: str) -> list[str]:
    return [f"{name} has an unknown field {key!r}" for key in mapping if key not in known]


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


# A sentence ends at . ! ? or …, maybe followed by closing quotes or brackets,
# then a space or the end.
_SENTENCE_END = re.compile(r"[.!?…]+['\"»)\]]*(?=\s|$)")


def _sentences(text: str) -> int:
    """How many sentences a text holds; a last one without a full stop still counts."""
    text = text.strip()
    ends = [m.end() for m in _SENTENCE_END.finditer(text)]
    unfinished = bool(text) and (not ends or ends[-1] != len(text))
    return len(ends) + unfinished
