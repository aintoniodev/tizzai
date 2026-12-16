"""The tutor's board tools beyond drawing: signal, clear, cross out, connect and move the view.

Each tool call reaches every device as a board operation and shows in the trace.
"""

from pathlib import Path

from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeTutor,
    ScriptedLearner,
    clear_signal,
    connect,
    cross_out,
    draw,
    move_view,
    run_headless_session,
    say,
    signal,
)
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


async def run(tmp_path, *steps):
    lesson = load_lesson(LESSON)
    session = await run_headless_session(
        lesson, FakeTutor(replies=[list(steps)]), ScriptedLearner(), trace_dir=tmp_path
    )
    return session, read_trace(session.trace_path)


def traced_ops(trace):
    return [e["op"] for e in trace if e["type"] == "board_op"]


async def test_a_signal_on_a_shape_reaches_the_device_and_the_trace(tmp_path):
    session, trace = await run(
        tmp_path, draw("respuesta"), say("Esta es la respuesta."), signal("respuesta", "circle")
    )

    expected = {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 2,
        "op": "signal",
        "shape_id": "respuesta",
        "mark": "circle",
    }
    assert session.device.board_ops()[-1] == expected
    assert traced_ops(trace)[-1] == expected


async def test_a_signal_on_a_shape_not_on_the_board_is_refused(tmp_path):
    session, trace = await run(tmp_path, signal("juez"), say("Mira el juez."))

    assert session.device.board_ops() == []
    assert traced_ops(trace) == []
    [refused] = [e for e in trace if e["type"] == "tool_refused"]
    assert refused["name"] == "signal_shape"
    assert "juez" in refused["error"]


async def test_clearing_the_signal_reaches_the_device_and_the_trace(tmp_path):
    session, trace = await run(
        tmp_path, draw("respuesta"), signal("respuesta"), say("Mira."), clear_signal()
    )

    expected = {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 3,
        "op": "clear-signal",
    }
    assert session.device.board_ops()[-1] == expected
    assert traced_ops(trace)[-1] == expected


async def test_crossing_out_a_shape_reaches_the_device_and_the_trace(tmp_path):
    session, trace = await run(tmp_path, draw("juez"), say("Este juez no vale."), cross_out("juez"))

    expected = {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 2,
        "op": "cross-out",
        "shape_id": "juez",
    }
    assert session.device.board_ops()[-1] == expected
    assert traced_ops(trace)[-1] == expected


async def test_connecting_two_shapes_draws_an_arrow_on_the_device_and_in_the_trace(tmp_path):
    session, trace = await run(
        tmp_path,
        draw("respuesta"),
        draw("juez"),
        connect("respuesta", "juez", "la lee"),
        say("El juez lee la respuesta."),
    )

    expected = {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 3,
        "op": "connect",
        "arrow": {"id": "respuesta->juez", "from": "respuesta", "to": "juez", "label": "la lee"},
    }
    assert session.device.board_ops()[-1] == expected
    assert traced_ops(trace)[-1] == expected


async def test_an_arrow_to_a_shape_not_on_the_board_is_refused(tmp_path):
    session, trace = await run(tmp_path, draw("respuesta"), connect("respuesta", "juez"))

    assert [op["op"] for op in session.device.board_ops()] == ["add-shape"]
    assert [e["name"] for e in trace if e["type"] == "tool_refused"] == ["connect_shapes"]


async def test_moving_the_view_to_a_shape_reaches_the_device_and_the_trace(tmp_path):
    session, trace = await run(tmp_path, draw("respuesta"), move_view("respuesta"))

    expected = {
        "type": "board-op",
        "session": session.trace_path.stem,
        "seq": 2,
        "op": "move-view",
        "shape_id": "respuesta",
    }
    assert session.device.board_ops()[-1] == expected
    assert traced_ops(trace)[-1] == expected
