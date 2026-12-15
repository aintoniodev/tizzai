"""Checks on a session's trace for the quality-bar items that code can verify.

Each check takes the trace's events, as :func:`tizzai.trace.read_trace` returns
them, and returns its problems in the order they happened; none means it passed.
"""


def one_check_question_per_segment(trace: list[dict]) -> list[str]:
    """Each time a segment is given, it closes with exactly one check question.

    A visit the learner cut short, by asking to skip it or go back, may end without
    its question; it still may not ask it twice.
    """
    problems = []
    segment: str | None = None
    asked = 0
    for event in trace:
        kind = event["type"]
        if kind == "segment_started":
            segment, asked = event["segment"], 0
        elif kind == "check_question" and event.get("segment") == segment:
            asked += 1
        elif kind == "segment_ended" and segment is not None:
            left_early = event.get("learner_asked", False)
            if asked > 1:
                problems.append(f"segment {segment!r} asked its check question {asked} times")
            elif asked == 0 and not left_early:
                problems.append(f"segment {segment!r} never asked its check question")
            segment = None
    return problems
