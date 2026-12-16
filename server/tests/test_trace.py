"""The trace of the tutor's speech, as the session's speech gate writes it."""

from pathlib import Path

from pipecat.frames.frames import InterruptionFrame, TTSStoppedFrame, TTSTextFrame
from pipecat.tests.utils import SleepFrame, run_test
from tizzai.lesson import load_lesson
from tizzai.session import Session, SpeechGate
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


def words(text: str) -> TTSTextFrame:
    frame = TTSTextFrame(text, text_type="sentence")
    frame.includes_inter_frame_spaces = True
    return frame


async def test_a_cut_sentence_is_written_before_the_interruption_and_the_board_freezing(
    tmp_path,
):
    # The gate writes the words it lets out and the cut as it passes them, so the
    # trace has them in order and in time order however late an observer would be.
    session = Session(load_lesson(LESSON), trace_dir=tmp_path, model="fake")
    await run_test(
        SpeechGate(session),
        frames_to_send=[
            words("Luego, un juez"),
            words(" lee esa"),
            SleepFrame(sleep=0.05),  # both chunks reach the speaker before the cut
            InterruptionFrame(),
            SleepFrame(sleep=0.05),
            words("Lee la respuesta."),
            TTSStoppedFrame(),
        ],
    )
    session.end()

    trace = [e for e in read_trace(session.trace_path) if e["type"] != "session_started"]
    assert [(e["type"], e.get("text") or e.get("op", {}).get("op")) for e in trace[:4]] == [
        ("tutor_sentence", "Luego, un juez lee esa"),
        ("interruption", None),
        ("board_op", "freeze"),
        ("question_context", None),
    ]
    assert [e["text"] for e in trace if e["type"] == "tutor_sentence"] == [
        "Luego, un juez lee esa",
        "Lee la respuesta.",
    ]
    times = [e["t"] for e in trace]
    assert times == sorted(times)
