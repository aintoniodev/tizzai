"""Sessions longer than one Gemini Live connection (ticket #9).

Gemini Live closes each connection after about 10 minutes. These tests run the
real Gemini Live service of the session against a fake Gemini Live server, with
no network, and look at the session from the outside: its trace, its board and
what reaches the fake server.
"""

from pathlib import Path

from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeGeminiLive,
    drop,
    going_away,
    pause,
    resumption_handle,
    run_offline_live_session,
    run_offline_voice_switch,
    speaks_unasked,
    turn_complete,
    tutor_draws,
    tutor_enters,
    tutor_says,
)
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


def events(trace, type):
    return [e for e in trace if e["type"] == type]


def segment_of(lesson, shape_id):
    for segment in lesson.segments:
        if any(shape.id == shape_id for shape in segment.shapes):
            return segment.id
    raise AssertionError(f"no segment draws {shape_id!r}")


async def test_a_dropped_connection_mid_segment_resumes_and_the_session_carries_on(tmp_path):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_enters("respuesta-y-juez"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            pause(),
            drop(),
        ],
        [
            tutor_draws("juez"),
            tutor_says("Luego, un juez lee esa respuesta y dice si pasa o no."),
            turn_complete(),
        ],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    [reconnection] = events(trace, "reconnection")
    assert reconnection["reason"] == "connection_lost"
    # The session stays in the segment it was in: it neither ends nor starts one.
    assert [(e["type"], e["segment"]) for e in trace if e["type"].startswith("segment_")] == [
        ("segment_started", "respuesta-y-juez"),
        ("segment_ended", "respuesta-y-juez"),
    ]
    assert events(trace, "segment_ended")[0]["t"] > events(trace, "tutor_sentence")[-1]["t"]
    assert reconnection["resumption_handle"] == "handle-1"
    assert gemini.handles() == [None, "handle-1"]

    # The tutor picks up the segment it was giving, on the same board.
    drawn = [(e["op"]["seq"], e["op"]["shape"]["id"]) for e in events(trace, "board_op")]
    assert drawn == [(1, "respuesta"), (2, "juez")]
    assert {segment_of(lesson, shape) for _, shape in drawn} == {"respuesta-y-juez"}
    sentences = events(trace, "tutor_sentence")
    after = [e["text"] for e in sentences if e["started_at"] > reconnection["t"]]
    assert after == ["Luego, un juez lee esa respuesta y dice si pasa o no."]
    assert [op["seq"] for op in session.device.board_ops()] == [1, 2]


async def test_told_the_connection_will_close_the_server_reconnects_with_the_latest_handle(
    tmp_path,
):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            turn_complete(),
            resumption_handle("handle-2"),
            going_away(seconds=30),
        ],
        [],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    [closing] = events(trace, "connection_closing")
    assert closing["time_left"] == 30
    [reconnection] = events(trace, "reconnection")
    assert reconnection["reason"] == "go_away"
    assert reconnection["resumption_handle"] == "handle-2"
    assert closing["t"] <= reconnection["t"]
    assert gemini.handles() == [None, "handle-2"]


async def test_told_mid_reply_the_server_reconnects_once_the_tutor_has_finished_it(tmp_path):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            going_away(seconds=30),
            pause(),
            tutor_draws("juez"),
            tutor_says("Luego, un juez lee esa respuesta y dice si pasa o no."),
            pause(),
            turn_complete(),
        ],
        [],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    [reconnection] = events(trace, "reconnection")
    assert reconnection["reason"] == "go_away"
    assert [e["text"] for e in events(trace, "tutor_sentence")] == [
        "Empezamos por la respuesta que da el modelo.",
        "Luego, un juez lee esa respuesta y dice si pasa o no.",
    ]
    assert all(e["t"] <= reconnection["t"] for e in events(trace, "tutor_sentence"))
    assert [op["seq"] for op in session.device.board_ops()] == [1, 2]


async def test_a_reply_still_going_when_the_connection_closes_carries_on_after_it(tmp_path):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            going_away(seconds=2.2),
            pause(seconds=5),
        ],
        [
            tutor_draws("juez"),
            tutor_says("Luego, un juez lee esa respuesta y dice si pasa o no."),
            turn_complete(),
        ],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    [reconnection] = events(trace, "reconnection")
    assert reconnection["reason"] == "go_away"
    assert reconnection["resumption_handle"] == "handle-1"
    sentences = events(trace, "tutor_sentence")
    after = [e["text"] for e in sentences if e["started_at"] > reconnection["t"]]
    assert after == ["Luego, un juez lee esa respuesta y dice si pasa o no."]
    assert [op["seq"] for op in session.device.board_ops()] == [1, 2]


async def test_every_connection_asks_gemini_to_compress_the_context(tmp_path):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [resumption_handle("handle-1"), tutor_says("Hola."), pause(), drop()],
        [tutor_says("Sigo."), turn_complete()],
    )

    await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    assert len(gemini.configs) == 2
    for config in gemini.configs:
        assert config.context_window_compression is not None
        assert config.context_window_compression.sliding_window is not None


async def test_planned_reconnections_never_count_as_failures(tmp_path):
    # Pipecat gives up after three failed connections in a row. A long session
    # reconnects every 10 minutes, so planned reconnections must not add up.
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        *[[resumption_handle(f"handle-{n}"), going_away(seconds=30)] for n in range(1, 5)],
        [],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    assert [e["resumption_handle"] for e in events(trace, "reconnection")] == [
        "handle-1",
        "handle-2",
        "handle-3",
        "handle-4",
    ]
    assert gemini.handles() == [None, "handle-1", "handle-2", "handle-3", "handle-4"]


async def test_a_tutor_cut_off_is_told_its_segment_and_what_is_left_to_draw(tmp_path):
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_enters("respuesta-y-juez"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            pause(),
            drop(),
        ],
        [pause(seconds=2)],
    )

    await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    [note] = gemini.notes()[1]
    assert 'segment "respuesta-y-juez"' in note
    assert 'do not draw them again: "respuesta".' in note
    assert 'shape_id "juez" just before' in note
    assert 'shape_id "respuesta"' not in note


async def test_a_tutor_that_resumes_by_itself_is_asked_to_carry_on_once_it_stops(tmp_path):
    # Gemini 4 Live sometimes finishes the cut-off sentence by itself once
    # resumed, then stops. Asking it to carry on while it speaks would
    # interrupt it; not asking at all would leave the segment unfinished.
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-1"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por"),
            pause(),
            drop(),
        ],
        [
            speaks_unasked(),
            tutor_says("la respuesta que da el modelo."),
            pause(seconds=2),
            turn_complete(),
            tutor_draws("juez"),
            tutor_says("Luego, un juez lee esa respuesta y dice si pasa o no."),
            turn_complete(),
        ],
    )

    session = await run_offline_live_session(lesson, gemini, trace_dir=tmp_path)

    trace = read_trace(session.trace_path)
    assert events(trace, "interruption") == []
    assert len(gemini.notes()[1]) == 1
    [reconnection] = events(trace, "reconnection")
    sentences = events(trace, "tutor_sentence")
    assert [e["text"] for e in sentences if e["started_at"] > reconnection["t"]] == [
        "la respuesta que da el modelo.",
        "Luego, un juez lee esa respuesta y dice si pasa o no.",
    ]
    assert [op["seq"] for op in session.device.board_ops()] == [1, 2]


async def test_a_voice_switch_is_not_a_reconnection_and_a_later_drop_resumes_the_session(tmp_path):
    # The voice moving to another device (#7) opens a new pipeline and a new
    # Gemini Live connection on the same session. That is not a dropped
    # connection: a GoAway pending on the old one is dropped with it. A drop on
    # the new connection resumes it, and the note names where the session is,
    # including what the first device's pipeline did.
    lesson = load_lesson(LESSON)
    gemini = FakeGeminiLive(
        [
            resumption_handle("handle-laptop"),
            tutor_enters("respuesta-y-juez"),
            tutor_draws("respuesta"),
            tutor_says("Empezamos por la respuesta que da el modelo."),
            going_away(seconds=30),
        ],
        [
            resumption_handle("handle-ipad"),
            tutor_says("Seguimos con la respuesta del modelo."),
            pause(),
            drop(),
        ],
        [
            tutor_draws("juez"),
            tutor_says("Luego, un juez lee esa respuesta y dice si pasa o no."),
            turn_complete(),
        ],
    )

    result = await run_offline_voice_switch(
        lesson, gemini, devices=("laptop", "ipad"), trace_dir=tmp_path
    )

    trace = read_trace(result.trace_path)
    assert [e["device"] for e in events(trace, "voice_device")][:2] == ["laptop", "ipad"]
    assert len(events(trace, "connection_closing")) == 1
    [reconnection] = events(trace, "reconnection")
    assert reconnection["reason"] == "connection_lost"
    assert reconnection["resumption_handle"] == "handle-ipad"
    # The new device's connection starts afresh from the session's context.
    assert gemini.handles() == [None, None, "handle-ipad"]
    [note] = gemini.notes()[2]
    assert 'segment "respuesta-y-juez"' in note
    assert 'do not draw them again: "respuesta".' in note
    assert 'shape_id "juez" just before' in note
    drawn = [(e["op"]["seq"], e["op"]["shape"]["id"]) for e in events(trace, "board_op")]
    assert drawn == [(1, "respuesta"), (2, "juez")]
