"""Interruptions: the learner speaks while the tutor speaks, as a whole session's trace shows it.

The fake speech-to-speech service plays Gemini Live's part: it notices the learner
a little after they start speaking, cancels the reply in progress, and answers once
they stop. The scripted learner interrupts at a given time into the tutor's reply.
"""

from pathlib import Path

from tizzai.checks import interruptions
from tizzai.lesson import load_lesson
from tizzai.testing import FakeTutor, ScriptedLearner, draw, interrupt, run_headless_session, say
from tizzai.trace import read_trace

JUEZ = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


async def run(tmp_path, tutor, *says):
    session = await run_headless_session(
        load_lesson(JUEZ), tutor, ScriptedLearner(says=list(says)), trace_dir=tmp_path
    )
    return session, read_trace(session.trace_path)


async def test_the_voice_stops_within_300_ms_of_the_learner_starting_to_speak(tmp_path):
    tutor = FakeTutor(
        replies=[[draw("respuesta"), say("Empezamos por la respuesta que da el modelo.", 1.0)]],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    _, trace = await run(tmp_path, tutor, interrupt("¿Qué respuesta?", after=0.5, seconds=0.4))

    [found] = interruptions(trace)
    assert found.voice_stopped is not None
    assert 0 <= found.stop_latency <= 0.3


async def test_the_answer_starts_within_1_s_of_the_learner_stopping(tmp_path):
    tutor = FakeTutor(
        replies=[[say("Empezamos por la respuesta que da el modelo.", 1.0)]],
        answers=[[say("Es lo que contesta el modelo.", 0.3)]],
    )

    _, trace = await run(tmp_path, tutor, interrupt("¿Qué respuesta?", after=0.3, seconds=0.4))

    [found] = interruptions(trace)
    assert found.answer_started is not None
    assert 0 < found.answer_latency <= 1.0
    answer = next(e for e in trace if e["type"] == "tutor_sentence" and e["t"] > found.at)
    assert answer["text"] == "Es lo que contesta el modelo."


async def test_after_the_answer_the_session_resumes_at_the_same_segment(tmp_path):
    tutor = FakeTutor.obedient(
        sentence_seconds=0.3, answers=[[say("El juez es otro modelo.", 0.2)]]
    )

    # Cut in the middle of the segment's second sentence, which names the judge.
    _, trace = await run(
        tmp_path, tutor, interrupt("¿Quién es el juez?", after=0.75), "Decide si pasa."
    )

    [found] = interruptions(trace)
    assert found.segment == "respuesta-y-juez"
    assert found.resumed_segment == "respuesta-y-juez"
    after = [e["text"] for e in trace if e["type"] == "tutor_sentence" and e["t"] > found.at]
    assert after[:2] == [
        "El juez es otro modelo.",
        "Luego, un juez lee esa respuesta y dice si pasa o no.",
    ]
    assert after[-1] == "Con tus palabras, ¿qué hace el juez con la respuesta del modelo?"
    assert [e["segment"] for e in trace if e["type"] == "segment_started"] == ["respuesta-y-juez"]
