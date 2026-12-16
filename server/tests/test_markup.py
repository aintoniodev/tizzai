"""Markup the model writes into its speech: tool calls as text, and stray tags.

Gemini Live sometimes writes a tool call as text (``<signal:call>draw_shape{...}``)
instead of calling the tool, and its transcription carries stray tokens such as
``<silent``. None of it is speech: the session strips it, records it, and draws a
shape whose call was written out, once.
"""

from pathlib import Path

from tizzai.checks import model_markup
from tizzai.lesson import load_lesson
from tizzai.markup import MarkupFilter, written_calls
from tizzai.testing import FakeTutor, ScriptedLearner, draw, go_to, run_headless_session, say
from tizzai.trace import read_trace

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


def stream(*chunks: str) -> tuple[str, list[str]]:
    """Feed chunks through a filter, then end the turn: the clean text and the markup."""
    markup = MarkupFilter()
    text, found = "", []
    for chunk in chunks:
        out = markup.feed(chunk)
        text += out.text
        found += out.markup
    out = markup.flush()
    return text + out.text, found + out.markup


def test_speech_without_markup_passes_untouched():
    text = "Lee la respuesta y le pone «pasa» o «no pasa». ¿Qué decide?"

    assert stream(text[:9], text[9:30], text[30:]) == (text, [])


def test_a_tool_call_written_as_text_is_stripped_even_split_across_chunks():
    text, found = stream(
        "<signal:call>draw_sh",
        "ape{shape_id:juez}</sig",
        "nal:call>Luego, un juez",
        " lee esa respuesta.",
    )

    assert text == "Luego, un juez lee esa respuesta."
    assert found == ["<signal:call>draw_shape{shape_id:juez}</signal:call>"]


def test_stray_tags_and_thoughts_are_stripped():
    assert stream("Dice si pasa o no.<signal></signal>") == (
        "Dice si pasa o no.",
        ["<signal></signal>"],
    )
    assert stream("<signal><thought>Calling go_to_segment.</thought>", "Empezamos.") == (
        "Empezamos.",
        ["<signal><thought>Calling go_to_segment.</thought>"],
    )
    assert stream("<silent") == ("", ["<silent"])
    assert stream("Pasa o no.", "<call:go_to_segment{segment_id:respuesta-y-juez}") == (
        "Pasa o no.",
        ["<call:go_to_segment{segment_id:respuesta-y-juez}"],
    )


def test_markup_between_sentences_leaves_one_space():
    text, _ = stream(
        "Dice si pasa o no.<signal:call>ask_check_question{segment_id:respuesta-y-juez}",
        "</signal:call> Con tus palabras, ¿qué hace?",
    )

    assert text == "Dice si pasa o no. Con tus palabras, ¿qué hace?"


def test_written_calls_are_read_with_their_arguments():
    markup = (
        "<signal:call>go_to_segment{learner_asked:false,segment_id:respuesta-y-juez}"
        '</signal:call><signal:call>draw_shape{"shape_id": "respuesta"}</signal:call>'
    )

    assert written_calls(markup) == [
        ("go_to_segment", {"learner_asked": False, "segment_id": "respuesta-y-juez"}),
        ("draw_shape", {"shape_id": "respuesta"}),
    ]
    assert written_calls("<signal:call>start_recap</signal:call>") == [("start_recap", {})]
    assert written_calls("<silent") == []


async def test_the_trace_keeps_the_speech_and_records_the_markup(tmp_path):
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                draw("respuesta"),
                say("Empezamos por la respuesta que da el modelo.<silent"),
            ]
        ]
    )

    session = await run_headless_session(
        load_lesson(LESSON), tutor, ScriptedLearner(), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    said = [e["text"] for e in trace if e["type"] == "tutor_sentence"]
    assert said == ["Empezamos por la respuesta que da el modelo."]
    assert [e["text"] for e in model_markup(trace)] == ["<silent"]


async def test_a_shape_whose_draw_call_was_written_out_is_drawn_before_its_sentence(tmp_path):
    sentence = "Luego, un juez lee esa respuesta y dice si pasa o no."
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                say(f"<signal:call>draw_shape{{shape_id:juez}}</signal:call>{sentence}"),
            ]
        ]
    )

    session = await run_headless_session(
        load_lesson(LESSON), tutor, ScriptedLearner(), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    [drawn] = [e for e in trace if e["type"] == "board_op" and e["op"]["op"] == "add-shape"]
    [spoken] = [e for e in trace if e["type"] == "tutor_sentence"]
    assert drawn["op"]["shape"]["id"] == "juez"
    assert spoken["text"] == sentence
    assert drawn["t"] <= spoken["started_at"]
    [markup] = model_markup(trace)
    assert markup["recovered"] == [{"name": "draw_shape", "arguments": {"shape_id": "juez"}}]
    assert [op["op"] for op in session.device.board_ops()] == ["add-shape"]


async def test_a_written_out_draw_is_not_drawn_again_when_the_tool_is_also_called(tmp_path):
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                say("<signal:call>draw_shape{shape_id:juez}</signal:call>Luego, un juez."),
                draw("juez"),
                say("Lee la respuesta."),
            ]
        ]
    )

    session = await run_headless_session(
        load_lesson(LESSON), tutor, ScriptedLearner(), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    adds = [e for e in trace if e["type"] == "board_op" and e["op"]["op"] == "add-shape"]
    assert len(adds) == 1
    assert [op["op"] for op in session.device.board_ops()] == ["add-shape"]


async def test_a_written_out_draw_of_a_shape_on_the_board_is_only_recorded(tmp_path):
    tutor = FakeTutor(
        replies=[
            [
                go_to("respuesta-y-juez"),
                draw("juez"),
                say("<signal:call>draw_shape{shape_id:juez}</signal:call>Luego, un juez."),
            ]
        ]
    )

    session = await run_headless_session(
        load_lesson(LESSON), tutor, ScriptedLearner(), trace_dir=tmp_path
    )

    trace = read_trace(session.trace_path)
    adds = [e for e in trace if e["type"] == "board_op" and e["op"]["op"] == "add-shape"]
    assert len(adds) == 1
    [markup] = model_markup(trace)
    assert markup["recovered"] == []
