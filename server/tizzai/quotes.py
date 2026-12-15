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
"""

import re
import unicodedata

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
