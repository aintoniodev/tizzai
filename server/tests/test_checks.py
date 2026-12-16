"""Trace checks: quality bar items that code can verify on a session's trace."""

from pathlib import Path

from tizzai.checks import unsignalled_sentences
from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeTutor,
    ScriptedLearner,
    clear_signal,
    draw,
    run_headless_session,
    say,
    signal,
)
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"

INTRO = [
    draw("respuesta"),
    say("Empezamos por la respuesta que da el modelo."),
    draw("juez"),
    say("Luego, un juez lee esa respuesta y dice si pasa o no."),
]


async def trace_of(tmp_path, *steps):
    session = await run_headless_session(
        load_lesson(LESSON), FakeTutor(replies=[list(steps)]), ScriptedLearner(), trace_dir=tmp_path
    )
    return read_trace(session.trace_path)


async def test_a_sentence_about_a_shape_on_the_board_passes_with_a_signal_on_it(tmp_path):
    trace = await trace_of(
        tmp_path, *INTRO, signal("respuesta"), say("Esa respuesta puede fallar.")
    )

    assert unsignalled_sentences(trace) == []


async def test_a_sentence_about_a_shape_on_the_board_without_a_signal_is_reported(tmp_path):
    trace = await trace_of(tmp_path, *INTRO, say("Esa respuesta puede fallar."))

    assert [v.sentence for v in unsignalled_sentences(trace)] == ["Esa respuesta puede fallar."]


async def test_a_signal_cleared_before_the_sentence_does_not_count(tmp_path):
    trace = await trace_of(
        tmp_path, *INTRO, signal("respuesta"), clear_signal(), say("La respuesta puede fallar.")
    )

    [violation] = unsignalled_sentences(trace)
    assert violation.shapes == ("respuesta",)


async def test_a_signal_on_another_shape_does_not_count(tmp_path):
    trace = await trace_of(tmp_path, *INTRO, signal("juez"), say("La respuesta puede fallar."))

    assert [v.sentence for v in unsignalled_sentences(trace)] == ["La respuesta puede fallar."]


async def test_a_signal_given_after_the_sentence_starts_is_reported(tmp_path):
    trace = await trace_of(
        tmp_path, *INTRO, say("La respuesta puede fallar.", seconds=0.1), signal("respuesta")
    )

    assert [v.sentence for v in unsignalled_sentences(trace)] == ["La respuesta puede fallar."]
