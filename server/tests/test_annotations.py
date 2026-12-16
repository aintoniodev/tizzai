"""Annotation perception: which tutor shapes a learner's mark encircles or touches.

The board of ``juez-en-dos-trazos``: "Respuesta" is a rectangle at (120, 160),
220 x 90; "Juez" an ellipse at (460, 160), 200 x 110, centred on (560, 215).
"""

import math
import time
from pathlib import Path

from tizzai.annotation import describe
from tizzai.lesson import load_lesson

LESSON = load_lesson(Path(__file__).parents[2] / "lessons" / "juez-en-dos-trazos.yaml")
SHAPES = [s for segment in LESSON.segments for s in segment.shapes]


def mark(kind: str, points: list[tuple[float, float]], **fields) -> dict:
    """A learner's mark as Excalidraw sends it: points relative to the element's x, y."""
    x0, y0 = points[0]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return {
        "id": "mark-1",
        "type": kind,
        "x": x0,
        "y": y0,
        "width": max(xs) - min(xs),
        "height": max(ys) - min(ys),
        "points": [[x - x0, y - y0] for x, y in points],
        **fields,
    }


def loop(cx, cy, rx, ry, *, turn=0.95, wobble=0.0, n=48) -> list[tuple[float, float]]:
    """A hand-drawn loop: ``turn`` of a full turn, its radius wobbling by ``wobble``."""
    points = []
    for i in range(n + 1):
        a = 2 * math.pi * turn * i / n
        r = 1 + wobble * math.sin(5 * a)
        points.append((cx + rx * r * math.cos(a), cy + ry * r * math.sin(a)))
    return points


def test_a_loop_drawn_around_a_shape_encircles_it():
    seen = describe(mark("freedraw", loop(560, 215, 130, 80, wobble=0.05)), SHAPES)

    assert seen.encircles == ["juez"]
    assert seen.touches == []
    assert '"Juez"' in seen.sentence
    assert "circled" in seen.sentence


def test_a_hand_drawn_circle_that_clips_a_rectangles_corners_still_encircles_it():
    # Respuesta's corners are 120 x 45 from its centre (230, 205): this ellipse
    # passes inside two of them.
    seen = describe(mark("freedraw", loop(230, 205, 135, 60, turn=1.0)), SHAPES)

    assert seen.encircles == ["respuesta"]


def test_an_open_curve_around_a_shape_does_not_encircle_it():
    seen = describe(mark("freedraw", loop(560, 215, 130, 80, turn=0.6)), SHAPES)

    assert seen.encircles == []


def test_a_loop_beside_a_shape_does_not_encircle_it():
    seen = describe(mark("freedraw", loop(560, 400, 60, 40)), SHAPES)

    assert seen.encircles == []
    assert seen.touches == []


def test_one_loop_around_both_shapes_encircles_both():
    seen = describe(mark("freedraw", loop(390, 215, 330, 120)), SHAPES)

    assert seen.encircles == ["respuesta", "juez"]
    assert '"Respuesta" (respuesta) and "Juez" (juez)' in seen.sentence


def test_a_stroke_across_a_shape_touches_it():
    seen = describe(mark("freedraw", [(100, 300), (200, 220), (260, 140)]), SHAPES)

    assert seen.touches == ["respuesta"]
    assert seen.sentence == 'The learner drew a mark touching "Respuesta" (respuesta).'


def test_a_stroke_that_stops_short_of_an_ellipse_does_not_touch_it():
    # Juez's box corner is (460, 160), but the ellipse itself is far from it.
    seen = describe(mark("line", [(430, 120), (465, 165)]), SHAPES)

    assert seen.touches == []
    assert seen.near == ["juez"]


def test_an_arrow_points_at_the_shape_at_its_tip():
    seen = describe(mark("arrow", [(400, 400), (550, 275)]), SHAPES)

    assert seen.points_at == ["juez"]
    assert seen.sentence == 'The learner drew an arrow pointing at "Juez" (juez).'


def test_text_written_beside_a_shape_is_quoted_and_placed_near_it():
    note = {
        "id": "t1",
        "type": "text",
        "x": 480,
        "y": 300,
        "width": 120,
        "height": 30,
        "text": "¿por qué?",
    }

    seen = describe(note, SHAPES)

    assert seen.text == "¿por qué?"
    assert seen.sentence == 'The learner wrote "¿por qué?" near "Juez" (juez).'


def test_a_mark_far_from_every_shape_is_on_an_empty_part_of_the_board():
    seen = describe(mark("freedraw", loop(900, 700, 40, 40)), SHAPES)

    assert seen.sentence == "The learner drew a mark on an empty part of the board."


def test_a_small_loop_on_part_of_a_shape_touches_it_without_encircling_it():
    seen = describe(mark("freedraw", loop(500, 215, 45, 45, turn=1.0)), SHAPES)

    assert seen.encircles == []
    assert seen.touches == ["juez"]


def test_a_mark_of_many_long_strokes_is_described_quickly():
    # Long strokes back and forth through Respuesta's centre (230, 205): sampling
    # each one every few pixels would take millions of points.
    ends = [(230 - 70_000, 205 - 70_000), (230 + 70_000, 205 + 70_000)]
    zigzag = [ends[i % 2] for i in range(400)]

    start = time.monotonic()
    seen = describe(mark("freedraw", zigzag), SHAPES)

    assert time.monotonic() - start < 1
    assert seen.touches == ["respuesta"]
