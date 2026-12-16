"""How a cited quote is found in its source's text.

Source files are text taken from books and papers (often copied out of a PDF), so the same
words can arrive with different spacing, quotation marks, dashes and line-end hyphenation.
A quote matches when it holds the same words, in the same order, with the same case and
punctuation, once those typographic differences are set aside. The texts here are written
for these tests.
"""

import pytest
from tizzai.quotes import appears_in

SOURCE = (
    "Un juez automático se compara con etiquetas\n"
    "humanas  antes de usarlo.\tSin esa compara-\n"
    "ción, su tasa de aprobados no dice nada.\n"
    "Lo llaman “acuerdo con las personas” y lo miden por casos.\n"
    "Es una auto-\nevaluación con trampa — dicen — y el riesgo crece…\n"
    "La de­finición exacta importa; la ﬁdelidad también.\n"
)


@pytest.mark.parametrize(
    "quote",
    [
        # whitespace: any run of spaces, tabs and line breaks is one space
        "se compara con etiquetas humanas antes de usarlo.",
        "usarlo. Sin esa",
        "  Un juez automático\n se compara  ",
        # a word hyphenated across a line break is the whole word
        "Sin esa comparación, su tasa",
        # a line-end hyphen may also be a compound's own hyphen: either spelling matches
        "Es una auto-evaluación con trampa",
        "Es una autoevaluación con trampa",
        # quotation marks: straight, curly and angle quotes are all the same mark
        "Lo llaman «acuerdo con las personas»",
        'Lo llaman "acuerdo con las personas"',
        # dashes of any length are the same mark
        "con trampa - dicen - y el riesgo",
        # an ellipsis is three dots; a no-break space is a space
        "y el riesgo crece...",
        # soft hyphens and ligatures from PDFs are ignored or spelt out
        "La definición exacta importa; la fidelidad también.",
    ],
)
def test_a_quote_matches_despite_typography(quote):
    assert appears_in(quote, SOURCE)


@pytest.mark.parametrize(
    "quote",
    [
        "Un juez automático se compara con etiquetas máquina",  # a word changed
        "Un juez se compara con etiquetas",  # a word dropped
        "un juez automático se compara",  # case differs
        "Sin esa comparación su tasa",  # punctuation dropped
        "uez automático se compara",  # starts in the middle of a word
        "se compara con etiq",  # ends in the middle of a word
        "lo escribió su coautor",  # mid-line, the source's hyphen is the word's own
        "evaluación con trampa",  # starts in the middle of a hyphenated word
    ],
)
def test_a_quote_that_differs_in_words_case_or_punctuation_does_not_match(quote):
    assert not appears_in(quote, SOURCE)
