"""Pause and resume, by voice and with the board's button, as a whole session's trace shows it."""

from pathlib import Path

from tizzai.lesson import load_lesson
from tizzai.testing import (
    FakeTutor,
    ScriptedLearner,
    draw,
    pause_lesson,
    press,
    resume_lesson,
    run_headless_session,
    say,
)
from tizzai.trace import read_trace

JUEZ = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


async def run(tmp_path, tutor, *says):
    session = await run_headless_session(
        load_lesson(JUEZ), tutor, ScriptedLearner(says=list(says)), trace_dir=tmp_path
    )
    return session, read_trace(session.trace_path)


def events(trace, *types):
    return [e for e in trace if e["type"] in types]


def board_ops(session):
    return [(op["op"], op.get("reason")) for op in session.device.board_ops()]


async def test_the_pause_button_silences_the_tutor_and_freezes_the_board_until_resume(tmp_path):
    tutor = FakeTutor(
        replies=[[draw("respuesta"), say("Empezamos por la respuesta que da el modelo.", 1.0)]]
    )

    session, trace = await run(
        tmp_path, tutor, press("pause", after=0.4), press("resume", after=0.5)
    )

    [paused] = events(trace, "paused")
    [resumed] = events(trace, "resumed")
    assert paused["by"] == resumed["by"] == "button"
    stopped = next(e for e in events(trace, "tutor_stopped_speaking") if e["t"] >= paused["t"])
    assert stopped["t"] - paused["t"] <= 0.3
    assert board_ops(session) == [("add-shape", None), ("freeze", "pause"), ("unfreeze", None)]
    said = [
        e for e in events(trace, "tutor_sentence") if paused["t"] < e["started_at"] < resumed["t"]
    ]
    assert said == []
    # After the resume the tutor goes on from the sentence the pause cut.
    after = [e["text"] for e in events(trace, "tutor_sentence") if e["t"] > resumed["t"]]
    assert after == ["Empezamos por la respuesta que da el modelo."]
    assert [e["cause"] for e in events(trace, "interruption")] == ["pause"]


async def test_the_tutor_says_nothing_while_paused_even_if_the_learner_talks(tmp_path):
    tutor = FakeTutor(
        replies=[
            [say("Empezamos por la respuesta que da el modelo.", 1.0)],
            [say("Esto no debería oírse.")],
        ]
    )

    _, trace = await run(
        tmp_path, tutor, press("pause", after=0.3), "¿Sigues ahí?", press("resume", after=0.3)
    )

    [paused] = events(trace, "paused")
    [resumed] = events(trace, "resumed")
    said = [e["text"] for e in events(trace, "tutor_sentence") if e["t"] > paused["t"]]
    assert "Esto no debería oírse." not in said
    assert said[-1] == "Empezamos por la respuesta que da el modelo."
    assert resumed["t"] > paused["t"]


async def test_the_learner_pauses_and_resumes_by_voice(tmp_path):
    tutor = FakeTutor(
        replies=[
            [draw("respuesta"), say("Empezamos por la respuesta que da el modelo.")],
            [pause_lesson(), say("Vale, paro aquí.")],
            [resume_lesson(), say("Seguimos.")],
        ]
    )

    session, trace = await run(tmp_path, tutor, "Para un momento.", "Ya puedes seguir.")

    [paused] = events(trace, "paused")
    [resumed] = events(trace, "resumed")
    assert paused["by"] == resumed["by"] == "voice"
    assert board_ops(session) == [("add-shape", None), ("freeze", "pause"), ("unfreeze", None)]
    said = [e["text"] for e in events(trace, "tutor_sentence")]
    assert said[-2:] == ["Vale, paro aquí.", "Seguimos."]


async def test_the_board_does_not_change_while_paused(tmp_path):
    tutor = FakeTutor(
        replies=[
            [say("Empezamos.")],
            [pause_lesson(), say("Vale."), draw("juez")],
        ]
    )

    session, trace = await run(tmp_path, tutor, "Para.")

    assert board_ops(session) == [("freeze", "pause")]
    [refused] = events(trace, "tool_refused")
    assert refused["name"] == "draw_shape"
