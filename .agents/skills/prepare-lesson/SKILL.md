---
name: prepare-lesson
description: Prepare a Tizzai lesson file from a topic and its sources, check it with `tizzai-check`, and put it in the right place (public lessons in `lessons/`, private ones only in the private folder). Use when asked to prepare, write, make or regenerate a lesson ("prepara una lección sobre…"), public or private.
---

# Prepare a lesson

A lesson is one YAML file the tutor gives live, by voice, while it draws (ADR-0003). You write it ahead; the voice model follows it step by step. Use the words of `GLOSSARY.md`: lesson, narrative thread, segment, check question, hint, private lesson.

You need from the user: **the topic**, **the sources** (files, links, notes, or "what you know, with references") and **public or private**. Ask only for what is missing. The language is Spanish (`es`) unless they say otherwise.

## 1. Decide where the file goes

- **Private** when the user says so, or when the lesson draws on a company's internal data or closely on a copyrighted work (a book, a paid course). If unsure, ask.
  Run `uv run tizzai-check --private-folder`. It prints the folder; write the file there and nowhere else, not even a draft inside the repository. If it fails, stop and tell the user to set `TIZZAI_PRIVATE_LESSONS` in `.env` to a folder outside the repository (ADR-0004).
- **Public** otherwise: `lessons/<id>.yaml`. No company names, no internal data, no personal data.

**Source files.** When the user gives sources as files (a book, a paper, a PDF), the lesson is private, and it cites them (section 3). Put each source's text, as UTF-8 plain text, in the private folder, for example `<folder>/fuentes/<source id>.txt`; convert a PDF with `pdftotext <file>.pdf <folder>/fuentes/<id>.txt`. Never copy a source into the repository, not even for a moment. A public lesson has no source files and no quotes.

The file name is the lesson id: short, lowercase, ASCII, words joined by `-` (`validar-un-juez`). An id must not repeat one in `lessons/` or the private folder. To regenerate a lesson, overwrite its file.

## 2. Read the sources and plan

1. Read every source. Note each claim you will teach, which source backs it and, when the source is a file, the exact passage that says it. Do not teach what no source backs; if you must, say so to the user.
2. Write the **narrative thread**: one sentence that says where the lesson goes. The tutor opens with it.
3. Cut the topic into **3 to 6 segments**. Each carries **one idea**, stated in one sentence, and follows from the one before, so the lesson reads as one story. If an idea needs "and also", it is two segments.

## 3. Write each segment

- `script`: what the tutor says, in order. Short sentences, about 15 words at most, one sentence per line. Spanish of Spain, to the learner as «tú». Spoken, so no lists, formulas in symbols, or long numbers; say «súmale…, réstale…» rather than writing an equation. One concrete example beats an abstract sentence.
- `shapes`: what the segment draws, at least one. `kind` is `rectangle`, `ellipse` or `diamond`. The `label` is written on the shape, so keep it to one to four words. `x`, `y` place it on the board: roughly 0 to 900 wide and 0 to 700 high, about 300 apart sideways and 200 down, with no overlaps; lay out the whole lesson so later segments use free space.
- `names`: on the sentence that talks about a shape, put that shape's id. The tutor draws the shape just before that sentence (and points at it on later mentions). Every shape must be named at least once, or it is never drawn. A sentence may name a shape of its own segment or of an earlier one.
- `check_question`: asks the learner to **explain** the idea in their own words: «Con tus palabras, ¿…?», «Explícame…», «¿Por qué…?». Never a yes/no question, and never «¿cuánto es…?» recall.
- `hints`: two, from gentle to strong. Each points the learner towards the idea without saying it. A hint that contains the answer is not a hint.
- `another_way`: the same idea explained another way, with a new drawing, for a learner who missed the check question twice. Its own `shapes` (at least one, new ids, placed in free space, for example to the right of the main drawing) and its own `script`, where every one of its shapes is named. Use a different angle: an everyday analogy or a worked example with small numbers. It may explain the idea, but it must not read out the answer to the check question word for word.

Write in **your own words**. Never copy a sentence from a source into what the tutor says, nor follow one sentence by sentence. Use « » for quotation marks, never `"`.

**Citations (private lessons with source files only).** On every sentence that makes a claim, in the script or in the `another_way`, add `cites`: the source's `id` and a `quote` copied verbatim from its file, the shortest passage that backs the claim (one sentence or less is typical), plus `where` (chapter or page) when you know it. Every segment cites at least one quote. Copy the quote exactly: same words, order, case and punctuation, whole words. Spacing, line breaks, the style of quotation marks and dashes, and line-end hyphenation do not matter. A quote is one unbroken passage; to skip words in between, cite two quotes. The tutor never sees the quotes; they let `tizzai-check` prove each claim is in the source. Write `cites` in block style, as in section 4, and put each quote in single quotes (`quote: '…'`, doubling any `'` inside): a quote's own `:`, `,`, `?` or `#` would otherwise break the YAML.

## 4. The format

```yaml
# <What the lesson teaches, one line.> Written in our own words.
# The format is described in server/tizzai/lesson.py; the lesson's id is this file's name.
title: Cómo se valida un juez LLM          # shown in the lesson picker
language: es
thread: Un juez LLM solo merece confianza si …   # one sentence
segments:
  - id: etiquetas-humanas                  # unique in the lesson
    idea: Para fiarte de un juez, lo comparas con …   # one sentence
    shapes:                                # shape ids are unique across the lesson
      - {id: casos, kind: rectangle, label: Casos, x: 80, y: 80}
    script:
      - say: Partimos de un montón de casos reales.
        names: casos
      - say: Una frase sin forma que nombrar.
    check_question: Con tus palabras, ¿por qué …?
    hints:
      - Sin algo con lo que comparar, ¿cómo …?
      - Piensa en la persona como …
    another_way:                           # after a second miss: the idea again, drawn anew
      shapes:
        - {id: examen, kind: rectangle, label: Examen corregido, x: 1100, y: 40}
      script:
        - say: Piensa en un examen que ya ha corregido un profesor.
          names: examen
sources:                                   # at least one; what the lesson is based on
  - title: Evals for AI Engineers
    author: Shreya Shankar y Hamel Husain   # optional
    url: https://…                          # optional; only a link you have seen
```

A private lesson with source files also gives each source an `id` and its `file`, and cites on its script lines:

```yaml
    script:
      - say: Antes de usar un juez, lo comparas con etiquetas humanas.
        names: casos
        cites:                             # the verbatim passages that back this claim
          - source: libro                  # a source id
            quote: '<passage copied exactly from the source file>'
            where: capítulo 3              # optional
sources:
  - id: libro                              # short, used by cites
    title: <the source's title>
    file: fuentes/libro.txt                # UTF-8 text, relative to the private folder
```

No other fields exist; a misspelt field is an error. `cites` and `file` never appear in a public lesson. `lessons/validar-un-juez.yaml` is a full example.

## 5. Check, and fix until it passes

```sh
uv run tizzai-check lessons/<id>.yaml              # public
uv run tizzai-check --private <folder>/<id>.yaml   # private: also refuses a path inside the repository
```

It prints `ok <id> (<path>)` or every problem at once. Fix them all and run it again until it prints `ok`. A lesson that fails is never done. For a quote it cannot find, copy the passage again from the source file; never edit the source file to fit the quote, and never drop a citation to make the check pass: if no passage backs the claim, change or drop the claim.

Then read the file once more against what the checker cannot see:

- [ ] Each segment holds one idea, and each follows from the one before.
- [ ] The tutor's sentences are short and sound spoken.
- [ ] Each check question asks the learner to explain, and no hint gives the answer away.
- [ ] Each another way explains the idea from a new angle, with a new drawing.
- [ ] Every claim is backed by a listed source; the tutor's sentences copy nothing.
- [ ] With source files, every claim cites the passage that says it, and that passage really says it (the checker only proves the words are there).
- [ ] A public lesson names no company and holds no internal data.

## 6. Report

Tell the user the file's path, where the source files went, the `tizzai-check` output, and what they should review (the Spanish, the facts, the drawing layout). Do not commit unless asked; never commit a private lesson. The lesson appears in the board's picker at the next load; to try it, pick it there.
