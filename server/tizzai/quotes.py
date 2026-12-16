"""Finding a lesson's cited quotes in the text of its sources (#12).

Source files are plain UTF-8 text, often copied out of a PDF, so the same words can come
with different typography. A quote matches when it holds the same words, in the same
order, with the same case and punctuation, starting and ending at word boundaries, once
these differences are set aside, on both sides:

- Unicode compatibility forms are folded (NFKC): ligatures such as «ﬁ» are spelt out,
  a no-break space is a space, and «…» is three dots. Soft hyphens are dropped.
- Every run of whitespace, line breaks included, is one space.
- Double quotation marks (" “ ” „ « ») are one mark, and so are single ones (' ‘ ’ ‹ ›).
- Dashes and hyphens of any length (- ‐ – — −) are one mark.
- In the source, a hyphen at a line end between two letters may be hyphenation or a
  compound word's own hyphen, so the quote may spell the word joined or hyphenated.
  A hyphen in the middle of a line is always the word's own.

:func:`quote_problems` checks a lesson's quotes this way. ``tizzai-check`` runs it, and so
does a session before it starts: a lesson whose quote is not in its source is refused like
any broken lesson. A quote that cannot be checked, its source file missing or unreadable,
is not taken as found.
"""

import re
import unicodedata
from pathlib import Path

from tizzai.config import REPO_ROOT, ConfigError, private_lessons_folder

_MARKS = str.maketrans(
    {
        **dict.fromkeys("“”„‟«»″〝〞", '"'),
        **dict.fromkeys("‘’‚‛‹›′", "'"),
        **dict.fromkeys("‐‑‒–—―−⁃", "-"),
        "­": None,  # soft hyphen
    }
)
# Where a source line ends in a hyphen between two letters; the word may be joined or not.
_LINE_END_HYPHEN = re.compile(r"(?<=[^\W\d_])-[^\S\n]*\n\s*(?=[^\W\d_])")
_BREAK = "\x00"


def appears_in(quote: str, text: str) -> bool:
    """Whether ``quote`` appears verbatim in ``text``, setting typography aside."""
    quote = _plain(quote)
    if not quote:
        return False
    return _pattern(quote).search(_plain(_LINE_END_HYPHEN.sub(_BREAK, _fold(text)))) is not None


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_MARKS)


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", _fold(text)).strip()


def _pattern(quote: str) -> re.Pattern:
    """A search for the quote in a plain source, where a line-end hyphen may sit between letters."""
    parts = []
    for index, char in enumerate(quote):
        before = quote[index - 1] if index else ""
        after = quote[index + 1] if index + 1 < len(quote) else ""
        if char == "-" and _letter(before) and _letter(after):
            parts.append(f"(?:-|{_BREAK})")
            continue
        parts.append(re.escape(char))
        if _letter(char) and _letter(after):
            parts.append(f"{_BREAK}?")
    start = rf"(?<![\w{_BREAK}])" if re.match(r"\w", quote[0]) else ""
    end = rf"(?![\w{_BREAK}])" if re.match(r"\w", quote[-1]) else ""
    return re.compile(start + "".join(parts) + end)


def _letter(char: str) -> bool:
    return char.isalpha()


def cited_quotes(raw: dict) -> list[tuple[str, dict]]:
    """Every quote a lesson cites, with its segment's id, those of each another way included.

    ``raw`` is a lesson file's contents that have passed the checker.
    """
    return [
        (seg["id"], cite)
        for seg in raw["segments"]
        for line in seg["script"] + seg["another_way"]["script"]
        for cite in line.get("cites") or ()
    ]


def quote_problems(path: Path, raw: dict) -> list[str]:
    """Every cited quote that cannot be found in its source's file, in the private folder.

    ``raw`` is the contents of the lesson file at ``path``, and has passed the checker.
    """
    cites = cited_quotes(raw)
    has_files = any(source.get("file") for source in raw.get("sources") or ())
    if not cites and not has_files:
        return []
    if REPO_ROOT.resolve() in Path(path).resolve().parents:
        return [
            "a lesson in the repository quotes its sources; quotes belong only in private "
            "lessons, and public ones stay in our own words (ADR-0004)"
        ]
    if not cites:
        return []
    try:
        folder = private_lessons_folder()
    except ConfigError:
        return [
            "the lesson quotes its sources, but TIZZAI_PRIVATE_LESSONS is not set, so the "
            "quotes cannot be checked"
        ]
    sources = {s["id"]: s for s in raw["sources"] if "id" in s}
    problems: list[str] = []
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
