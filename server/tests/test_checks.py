"""Trace checks: quality bar items that code can verify on a session's trace."""

from pathlib import Path

import pytest
from tizzai.checks import (
    UnnamedShape,
    interruptions,
    late_shapes,
    unnamed_shapes,
    unsignalled_sentences,
)
from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeTutor,
    ScriptedLearner,
    clear_signal,
    draw,
    go_to,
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


RESPUESTA = {"id": "respuesta", "kind": "rectangle", "label": "Respuesta", "x": 120, "y": 160}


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


# Times from a live run on Gemini 4 Live: Gemini cut the tutor off before Silero was
# sure the learner spoke, so the learner's start is written after the interruption.
LIVE_INTERRUPTION = [
    {"t": 2.09, "type": "segment_started", "segment": "respuesta-y-juez"},
    {"t": 1.27, "type": "tutor_started_speaking"},
    {"t": 4.632, "type": "interruption", "cause": "learner"},
    {"t": 4.640, "type": "tutor_stopped_speaking"},
    {"t": 4.736, "type": "learner_started_speaking", "onset": 4.536},
    {"t": 7.185, "type": "learner_stopped_speaking", "end": 6.985},
    {"t": 7.923, "type": "learner_said", "text": "¿Quién lee la respuesta?"},
    {"t": 8.411, "type": "tutor_started_speaking"},
    {
        "t": 9.178,
        "type": "tutor_sentence",
        "text": "Exacto, tú actúas como el juez.",
        "started_at": 8.403,
    },
    {"t": 19.746, "type": "tutor_stopped_speaking"},
]


def test_an_interruption_is_timed_from_the_learners_onset_even_when_detected_late():
    [found] = interruptions(LIVE_INTERRUPTION)

    assert found.stop_latency == pytest.approx(0.104)
    assert found.answer_latency == pytest.approx(1.426)
    assert found.segment == found.resumed_segment == "respuesta-y-juez"


def test_a_pause_is_not_an_interruption_by_the_learner():
    trace = [
        {"t": 1.0, "type": "tutor_started_speaking"},
        {"t": 1.5, "type": "paused", "by": "button"},
        {"t": 1.5, "type": "interruption", "cause": "pause"},
        {"t": 1.51, "type": "tutor_stopped_speaking"},
    ]

    assert interruptions(trace) == []


def test_the_answer_is_timed_from_the_end_of_a_question_with_pauses_in_it():
    # From a second live run: the learner paused twice while asking.
    trace = [
        {"t": 1.19, "type": "segment_started", "segment": "respuesta-y-juez"},
        {"t": 2.84, "type": "tutor_started_speaking"},
        {"t": 5.935, "type": "interruption", "cause": "learner"},
        {"t": 5.939, "type": "tutor_stopped_speaking"},
        {"t": 6.125, "type": "learner_started_speaking", "onset": 5.925},
        {"t": 6.566, "type": "learner_stopped_speaking", "end": 6.366},
        {"t": 6.857, "type": "learner_started_speaking", "onset": 6.657},
        {"t": 7.810, "type": "learner_stopped_speaking", "end": 7.610},
        {"t": 8.150, "type": "learner_started_speaking", "onset": 7.950},
        {"t": 9.725, "type": "learner_stopped_speaking", "end": 9.525},
        {"t": 11.435, "type": "tutor_started_speaking"},
        {"t": 15.154, "type": "tutor_sentence", "text": "Como decía...", "started_at": 11.829},
        {"t": 19.802, "type": "segment_ended", "segment": "respuesta-y-juez"},
    ]

    [found] = interruptions(trace)

    assert found.learner_started == 5.925
    assert found.answer_latency == pytest.approx(1.910)
    assert found.resumed_segment == "respuesta-y-juez"


def test_a_shape_drawn_after_the_sentence_that_names_it_is_late():
    # Fixed times, so the lag does not depend on how loaded the machine is.
    trace = [
        {"t": 1.0, "type": "segment_started", "segment": "respuesta-y-juez"},
        {
            "t": 3.2,
            "type": "tutor_sentence",
            "text": "Empezamos por la respuesta que da el modelo.",
            "started_at": 1.5,
        },
        {"t": 1.75, "type": "board_op", "op": {"op": "add-shape", "shape": RESPUESTA}},
    ]

    [late] = late_shapes(trace)
    assert late.shape == "respuesta"
    assert late.sentence == "Empezamos por la respuesta que da el modelo."
    assert late.lag == pytest.approx(0.25)


async def test_shapes_drawn_just_before_their_sentences_are_on_time(tmp_path):
    trace = await trace_of(tmp_path, go_to("respuesta-y-juez"), *INTRO)

    assert late_shapes(trace) == []


async def test_the_opening_sentence_may_name_shapes_before_any_segment_draws_them(tmp_path):
    session = await run_headless_session(
        load_lesson(LESSON),
        FakeTutor.obedient(),
        ScriptedLearner(says=["Decide si pasa."]),
        trace_dir=tmp_path,
    )
    trace = read_trace(session.trace_path)

    opening = next(e for e in trace if e["type"] == "tutor_sentence")
    assert "juez" in opening["text"]
    assert late_shapes(trace) == []


def test_a_shape_drawn_but_never_named_in_its_segment_is_reported():
    # From a live run: after an interruption the tutor went straight to the check
    # question, so neither of the segment's sentences was said.
    juez = {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}
    trace = [
        {"t": 1.0, "type": "segment_started", "segment": "respuesta-y-juez"},
        {"t": 1.1, "type": "board_op", "op": {"op": "add-shape", "shape": RESPUESTA}},
        {"t": 1.2, "type": "board_op", "op": {"op": "add-shape", "shape": juez}},
        {"t": 4.0, "type": "tutor_sentence", "text": "El juez la lee.", "started_at": 3.0},
        {"t": 9.0, "type": "segment_ended", "segment": "respuesta-y-juez"},
        {"t": 9.5, "type": "tutor_sentence", "text": "La respuesta pasa.", "started_at": 9.4},
    ]

    assert unnamed_shapes(trace) == [UnnamedShape("respuesta", "respuesta-y-juez", 1.1)]


def test_an_interruption_counts_when_the_onset_estimate_falls_just_after_it():
    # From a live run: Silero's onset estimate fell 6 ms after Gemini cut the tutor off.
    trace = [
        {"t": 1.10, "type": "segment_started", "segment": "respuesta-y-juez"},
        {"t": 1.726, "type": "tutor_started_speaking"},
        {"t": 4.773, "type": "interruption", "cause": "learner"},
        {"t": 4.784, "type": "tutor_stopped_speaking"},
        {"t": 4.979, "type": "learner_started_speaking", "onset": 4.779},
        {"t": 9.215, "type": "learner_stopped_speaking", "end": 9.015},
        {"t": 9.939, "type": "tutor_started_speaking"},
    ]

    [found] = interruptions(trace)

    assert found.learner_started == 4.779
    assert found.stop_latency == pytest.approx(0.005)
    assert found.answer_latency == pytest.approx(0.924)
