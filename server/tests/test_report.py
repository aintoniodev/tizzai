"""`tizzai-report`: the owner's quality-bar report on a session's trace, labels and summary.

Traces come from whole sessions run headless against the fake speech-to-speech
service, or are written by hand where a session that fails is easier to write than
to provoke.
"""

import json
import re
import subprocess
from pathlib import Path

from tizzai.config import REPO_ROOT
from tizzai.lesson import load_lesson
from tizzai.report import label_path, main
from tizzai.testing import FakeTutor, ScriptedLearner, interrupt, miss, run_headless_session, say

LESSON = Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml"


async def interrupted_session_with_a_miss(sessions: Path) -> Path:
    """The learner cuts the tutor off mid-segment, then misses the check question once."""
    tutor = FakeTutor.obedient(
        sentence_seconds=0.3, answers=[[say("El juez es otro modelo.", 0.2)]]
    )
    learner = ScriptedLearner(
        says=[
            interrupt("¿Quién es el juez?", during="Luego, un juez"),
            miss("Ni idea."),
            "Decide si pasa.",
        ]
    )
    session = await run_headless_session(load_lesson(LESSON), tutor, learner, trace_dir=sessions)
    return session.trace_path


def report_lines(capsys, *argv) -> list[str]:
    assert main(list(argv)) == 0
    return capsys.readouterr().out.splitlines()


def line(lines: list[str], pattern: str) -> str:
    found = [x for x in lines if re.search(pattern, x)]
    assert len(found) == 1, f"{pattern!r} in:\n" + "\n".join(lines)
    return found[0]


async def test_the_report_on_a_fake_session_lists_each_item_with_pass_or_fail_and_numbers(
    tmp_path, capsys
):
    trace = await interrupted_session_with_a_miss(tmp_path)

    lines = report_lines(capsys, "show", str(trace))

    # The obedient fake draws on time but never signals: six later sentences name a
    # shape on the board (the answer, the resumed sentence, the check question, the
    # hint and the two recap sentences).
    sync = line(lines, r"^\w+ +Sync")
    assert re.search(r"^FAIL +Sync +0 of 2 shapes drawn late, 6 sentences unsignalled", sync)
    assert any("«Con tus palabras" in x and "with no signal" in x for x in lines)
    stop = line(lines, "Interruption")
    assert re.search(r"^PASS +Interruption +voice stopped in \d+ ms \(goal 300 ms\)", stop)
    assert "measured from voice detection" in "\n".join(lines)
    answer = line(lines, r"\bAnswer\b")
    assert re.search(
        r"^PASS +Answer +answer started \d+ ms after the learner stopped \(goal 1 s\)", answer
    )
    assert re.search(
        r"^PASS +Check questions +1 segment visit, 1 check question", line(lines, "Check questions")
    )
    hints = line(lines, r"^\w+ +Hints")
    assert re.search(r"^LISTEN +Hints +1 missed answer: 1 hint, 0 another way", hints)
    assert any("Fíjate en lo que entra en el juez y en lo que sale de él." in x for x in lines)


def write_trace(sessions: Path, name: str, events: list[dict]) -> Path:
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / f"{name}.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


# A segment that asks its check question twice, and an interruption the tutor is slow to take.
SLOW = [
    {"t": 0.0, "type": "session_started", "lesson": "juez-en-dos-trazos", "model": "fake-s2s"},
    {"t": 0.1, "type": "segment_started", "segment": "respuesta-y-juez"},
    {"t": 0.2, "type": "tutor_started_speaking"},
    {"t": 1.1, "type": "learner_started_speaking", "onset": 1.0},
    {"t": 1.2, "type": "interruption", "cause": "learner"},
    {"t": 1.45, "type": "tutor_stopped_speaking"},
    {"t": 2.1, "type": "learner_stopped_speaking", "end": 2.0},
    {"t": 3.5, "type": "tutor_started_speaking"},
    {"t": 3.6, "type": "check_question", "segment": "respuesta-y-juez"},
    {"t": 3.7, "type": "check_question", "segment": "respuesta-y-juez"},
    {"t": 3.8, "type": "segment_ended", "segment": "respuesta-y-juez"},
    {"t": 3.9, "type": "session_ended"},
]


def test_a_shape_never_named_in_its_segment_fails_sync(tmp_path, capsys):
    shape = {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}
    trace = write_trace(
        tmp_path,
        "20261216T110000000000Z-juez-en-dos-trazos",
        [
            {"t": 0.0, "type": "session_started", "lesson": "juez-en-dos-trazos"},
            {"t": 0.1, "type": "segment_started", "segment": "respuesta-y-juez"},
            {"t": 0.2, "type": "board_op", "op": {"op": "add-shape", "shape": shape}},
            {"t": 2.0, "type": "tutor_sentence", "text": "¿Qué hace?", "started_at": 1.0},
            {"t": 2.5, "type": "segment_ended", "segment": "respuesta-y-juez"},
            {"t": 3.0, "type": "session_ended"},
        ],
    )

    lines = report_lines(capsys, "show", str(trace))

    sync = line(lines, r"^\w+ +Sync")
    assert re.search(r"^FAIL +Sync .*, 1 shape never named \(a sentence skipped\?\)", sync)
    assert any("'juez' drawn at 0.20 s in respuesta-y-juez, never named" in x for x in lines)


def test_markup_the_model_wrote_counts_as_a_sync_risk(tmp_path, capsys):
    shape = {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}
    drawn = "<signal:call>draw_shape{shape_id:juez}</signal:call>"
    asked = "<signal:call>ask_check_question{segment_id:respuesta-y-juez}</signal:call>"
    trace = write_trace(
        tmp_path,
        "20261216T100000000000Z-juez-en-dos-trazos",
        [
            {"t": 0.0, "type": "session_started", "lesson": "juez-en-dos-trazos"},
            {"t": 0.1, "type": "segment_started", "segment": "respuesta-y-juez"},
            {"t": 0.2, "type": "board_op", "op": {"op": "add-shape", "shape": shape}},
            {"t": 0.2, "type": "model_markup", "text": drawn, "recovered": [{"name": "x"}]},
            {"t": 0.3, "type": "model_markup", "text": asked, "recovered": []},
            {"t": 0.4, "type": "model_markup", "text": "<silent", "recovered": []},
            {"t": 0.5, "type": "session_ended"},
        ],
    )

    lines = report_lines(capsys, "show", str(trace))

    sync = line(lines, r"^\w+ +Sync")
    assert re.search(r"^FAIL +Sync .*3 pieces of model markup, 1 call written out and lost", sync)
    assert any(f"{asked} at 0.30 s: not applied" in x for x in lines)
    assert any(f"{drawn} at 0.20 s: applied" in x for x in lines)


def test_the_report_fails_items_that_miss_their_goal_and_shows_by_how_much(tmp_path, capsys):
    trace = write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)

    lines = report_lines(capsys, "show", str(trace))

    assert re.search(
        r"^FAIL +Interruption +voice stopped in 450 ms \(goal 300 ms\)", line(lines, "Interruption")
    )
    assert re.search(
        r"^FAIL +Answer +answer started 1500 ms after the learner stopped",
        line(lines, r"\bAnswer\b"),
    )
    assert re.search(r"^FAIL +Check questions", line(lines, "Check questions"))
    assert any("asked its check question 2 times" in x for x in lines)
    assert re.search(r"^N/A +Hints +no missed answers", line(lines, r"^\w+/?\w* +Hints"))


def test_show_reads_the_latest_session_or_one_named_by_part_of_its_name(tmp_path, capsys):
    write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)
    write_trace(tmp_path, "20261216T100000000000Z-validar-un-juez", SLOW[:1])

    latest = report_lines(capsys, "--sessions", str(tmp_path), "show")
    named = report_lines(capsys, "--sessions", str(tmp_path), "show", "T0900")

    assert latest[0] == "Session 20261216T100000000000Z-validar-un-juez"
    assert named[0] == "Session 20261216T090000000000Z-juez-en-dos-trazos"


def test_a_name_that_matches_no_session_or_several_is_an_error(tmp_path, capsys):
    write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)
    write_trace(tmp_path, "20261216T100000000000Z-validar-un-juez", SLOW[:1])

    assert main(["--sessions", str(tmp_path), "show", "nada"]) == 1
    assert "no session matches 'nada'" in capsys.readouterr().err
    assert main(["--sessions", str(tmp_path), "show", "juez"]) == 1
    assert "2 sessions match 'juez'" in capsys.readouterr().err


def test_the_owner_labels_a_session_fail_with_the_first_thing_that_went_wrong(tmp_path, capsys):
    trace = write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)

    report_lines(
        capsys,
        "--sessions",
        str(tmp_path),
        "label",
        "T0900",
        "fail",
        "--item",
        "interruption",
        "--note",
        "kept talking over my question",
    )
    lines = report_lines(capsys, "show", str(trace))

    assert lines[-1] == "Label: fail, interruption: kept talking over my question"
    stored = json.loads(label_path(trace).read_text(encoding="utf-8"))
    assert (stored["verdict"], stored["item"]) == ("fail", "interruption")
    assert label_path(trace).parent == trace.parent


def test_a_fail_label_needs_the_item_and_a_note(tmp_path, capsys):
    trace = write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)

    assert main(["label", str(trace), "fail", "--item", "sync"]) == 1
    assert "a fail label needs --note" in capsys.readouterr().err
    assert main(["label", str(trace), "fail", "--note", "drew late"]) == 1
    assert "a fail label needs --item" in capsys.readouterr().err
    assert not label_path(trace).exists()


def test_a_session_can_be_labelled_pass_and_relabelled(tmp_path, capsys):
    trace = write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)

    report_lines(capsys, "label", str(trace), "fail", "--item", "sync", "--note", "late")
    report_lines(capsys, "label", str(trace), "pass")

    assert report_lines(capsys, "show", str(trace))[-1] == "Label: pass"


def test_labels_of_recorded_sessions_are_never_committed():
    label = label_path(REPO_ROOT / "sessions" / "20261216T090000000000Z-juez-en-dos-trazos.jsonl")

    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--quiet", str(label)], cwd=REPO_ROOT
    )
    assert ignored.returncode == 0, f"{label} is not ignored by git"


def label(capsys, sessions: Path, name: str, *args: str) -> None:
    report_lines(capsys, "--sessions", str(sessions), "label", name, *args)


def test_the_list_shows_every_session_with_its_label_and_its_checks(tmp_path, capsys):
    write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW)
    write_trace(tmp_path, "20261216T100000000000Z-validar-un-juez", SLOW[:1])
    label(capsys, tmp_path, "T0900", "fail", "--item", "interruption", "--note", "talked over me")

    lines = report_lines(capsys, "--sessions", str(tmp_path), "list")

    assert re.search(
        r"^20261216T090000000000Z-juez-en-dos-trazos +fail +3 checks fail "
        r"+interruption: talked over me$",
        line(lines, "T0900"),
    )
    assert re.search(
        r"^20261216T100000000000Z-validar-un-juez +unlabelled +checks ok$", line(lines, "T1000")
    )


def test_the_summary_groups_the_notes_of_failed_sessions_so_failure_modes_stand_out(
    tmp_path, capsys
):
    for hour in ("09", "10", "11", "12", "13"):
        write_trace(tmp_path, f"20261216T{hour}0000000000Z-juez-en-dos-trazos", SLOW[:1])
    label(capsys, tmp_path, "T09", "fail", "--item", "sync", "--note", "drew the judge late")
    label(capsys, tmp_path, "T10", "pass")
    label(capsys, tmp_path, "T11", "fail", "--item", "interruption", "--note", "kept talking")
    label(capsys, tmp_path, "T12", "fail", "--item", "sync", "--note", "no signal on the judge")

    lines = report_lines(capsys, "--sessions", str(tmp_path), "summary")

    assert lines[:2] == ["4 labelled sessions: 1 pass, 3 fail. 1 session unlabelled.", ""]
    assert lines[2:] == [
        "Failure modes, most frequent first:",
        "  sync (2 sessions)",
        "    20261216T090000000000Z-juez-en-dos-trazos: drew the judge late",
        "    20261216T120000000000Z-juez-en-dos-trazos: no signal on the judge",
        "  interruption (1 session)",
        "    20261216T110000000000Z-juez-en-dos-trazos: kept talking",
    ]


def test_the_summary_says_when_no_session_is_labelled_yet(tmp_path, capsys):
    write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW[:1])

    lines = report_lines(capsys, "--sessions", str(tmp_path), "summary")

    assert lines == ["No labelled sessions yet. 1 session unlabelled."]


def test_the_list_and_summary_go_on_past_a_session_they_cannot_read(tmp_path, capsys):
    # A server killed mid-write leaves its trace's last line cut off: the rest still reads.
    cut = write_trace(tmp_path, "20261216T090000000000Z-juez-en-dos-trazos", SLOW[:1])
    cut.write_text(cut.read_text(encoding="utf-8") + '{"t": 0.5, "type": "tutor_sta', "utf-8")
    garbled = write_trace(tmp_path, "20261216T100000000000Z-juez-en-dos-trazos", SLOW[:1])
    garbled.write_text("not json\n" + garbled.read_text(encoding="utf-8"), "utf-8")
    write_trace(tmp_path, "20261216T110000000000Z-juez-en-dos-trazos", SLOW[:1])
    label(capsys, tmp_path, "T11", "pass")
    label_path(tmp_path / "20261216T110000000000Z-juez-en-dos-trazos.jsonl").write_text(
        '{"verdict": "pa', "utf-8"
    )
    write_trace(tmp_path, "20261216T120000000000Z-juez-en-dos-trazos", SLOW[:1])
    label(capsys, tmp_path, "T12", "pass")

    listed = report_lines(capsys, "--sessions", str(tmp_path), "list")
    summary = report_lines(capsys, "--sessions", str(tmp_path), "summary")

    assert re.search(r"T09\S+ +unlabelled +checks ok$", line(listed, "T09"))
    assert re.search(r"T10\S+ +unlabelled +unreadable$", line(listed, "T10"))
    assert re.search(r"T11\S+ +unreadable +checks ok$", line(listed, "T11"))
    assert re.search(r"T12\S+ +pass +checks ok$", line(listed, "T12"))
    assert summary == [
        "1 labelled session: 1 pass, 0 fail. 2 sessions unlabelled. "
        "1 label unreadable: 20261216T110000000000Z-juez-en-dos-trazos."
    ]


def test_the_list_shows_a_refused_session_as_refused(tmp_path, capsys):
    refused = {"t": 0.0, "type": "session_refused", "lesson": "roto", "problems": ["no thread"]}
    write_trace(tmp_path, "20261216T090000000000Z-roto", [refused])

    lines = report_lines(capsys, "--sessions", str(tmp_path), "list")

    assert re.search(r"^20261216T090000000000Z-roto +unlabelled +refused$", line(lines, "T09"))
