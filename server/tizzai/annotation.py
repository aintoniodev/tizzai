"""Annotation perception: what a learner's mark on the board is about, told in one sentence.

An annotation reaches the tutor as a short description: which of the tutor's
shapes it encircles or touches, and any text it holds. The server works it out
from the mark's geometry, in scene coordinates:

- A mark **encircles** a shape when it is a loop around it: its two ends meet
  (the gap between them is at most a third of the loop's size, or 40 px), the
  shape's centre is inside the loop, and so is at least ``ENCIRCLED_SHARE`` of
  the shape's area. A hand-drawn circle may clip a rectangle's corners; it still counts.
- A mark **touches** a shape when any point of its stroke comes within
  ``TOUCH_MARGIN`` of the shape's outline, or inside it, and it does not encircle it.
- An arrow **points at** the shape its tip is closest to, within ``TOUCH_MARGIN``.
- A mark that encircles, touches and points at nothing is **near** the closest
  shape within ``NEAR_DISTANCE``, if any.

The tutor's shapes have the sizes the board draws them at (``web/src/board.ts``,
``SIZE``): keep the two tables in step.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from tizzai.lesson import Shape

SHAPE_SIZES = {
    "rectangle": (220.0, 90.0),
    "ellipse": (200.0, 110.0),
    "diamond": (160.0, 160.0),
}
ENCIRCLED_SHARE = 0.75
TOUCH_MARGIN = 10.0
NEAR_DISTANCE = 80.0
LINEAR = ("freedraw", "line", "arrow")
BOXES = ("rectangle", "ellipse", "diamond", "text")
KINDS = (*LINEAR, *BOXES)

Point = tuple[float, float]


@dataclass(frozen=True)
class Seen:
    """What a mark is about: the tutor shapes it relates to, by id, and its text."""

    encircles: list[str] = field(default_factory=list)
    touches: list[str] = field(default_factory=list)
    points_at: list[str] = field(default_factory=list)
    near: list[str] = field(default_factory=list)
    text: str | None = None
    sentence: str = ""


def describe(element: dict, shapes: Iterable[Shape]) -> Seen:
    """Describe a learner's mark (an Excalidraw element) against the tutor's shapes on the board."""
    shapes = list(shapes)
    path, closed = _stroke(element)
    kind = element.get("type")
    text = str(element.get("text") or "").strip() or None
    encircles = [] if kind == "text" else [s.id for s in shapes if _encircles(path, closed, s)]
    touches = [s.id for s in shapes if s.id not in encircles and _touches(path, closed, s)]
    points_at: list[str] = []
    if kind == "arrow" and len(path) >= 2:
        tip = path[-1]
        target = min(shapes, key=lambda s: _distance(tip, s), default=None)
        if target is not None and _distance(tip, target) <= TOUCH_MARGIN:
            points_at = [target.id]
            touches = [s for s in touches if s != target.id]
    near: list[str] = []
    if not (encircles or touches or points_at) and path:
        closest = min(shapes, key=lambda s: min(_distance(p, s) for p in path), default=None)
        if closest is not None and min(_distance(p, closest) for p in path) <= NEAR_DISTANCE:
            near = [closest.id]
    seen = Seen(encircles, touches, points_at, near, text)
    labels = {s.id: s.label for s in shapes}
    return Seen(encircles, touches, points_at, near, text, _sentence(seen, kind, labels))


def _sentence(seen: Seen, kind: str | None, labels: dict[str, str]) -> str:
    def names(ids: list[str]) -> str:
        quoted = [f'"{labels[i]}" ({i})' for i in ids]
        return quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " and " + quoted[-1]

    if kind == "text":
        what = f'The learner wrote "{seen.text}"' if seen.text else "The learner wrote on the board"
    elif seen.encircles:
        what = f"The learner circled {names(seen.encircles)}"
    elif seen.points_at:
        what = f"The learner drew an arrow pointing at {names(seen.points_at)}"
    else:
        what = "The learner drew a mark"
    parts = [what]
    if seen.touches:
        parts.append(f"{'on' if kind == 'text' else 'touching'} {names(seen.touches)}")
    if seen.near:
        parts.append(f"near {names(seen.near)}")
    if not (seen.encircles or seen.touches or seen.points_at or seen.near):
        parts.append("on an empty part of the board")
    if kind != "text" and seen.text:
        parts.append(f'with the text "{seen.text}"')
    return " ".join(parts) + "."


def _stroke(element: dict) -> tuple[list[Point], bool]:
    """The mark's stroke in scene coordinates, and whether it is a closed outline."""
    x, y = float(element.get("x", 0)), float(element.get("y", 0))
    kind = element.get("type")
    if kind in LINEAR:
        return [(x + float(px), y + float(py)) for px, py in element.get("points") or []], False
    w, h = float(element.get("width", 0)), float(element.get("height", 0))
    return _outline(kind or "rectangle", x, y, w, h), True


def _outline(kind: str, x: float, y: float, w: float, h: float, n: int = 8) -> list[Point]:
    cx, cy, hw, hh = x + w / 2, y + h / 2, w / 2, h / 2
    if kind == "ellipse":
        return [
            (cx + hw * math.cos(2 * math.pi * i / n), cy + hh * math.sin(2 * math.pi * i / n))
            for i in range(n)
        ]
    if kind == "diamond":
        return [
            (cx, y),
            (cx + hw / 2, cy - hh / 2),
            (x + w, cy),
            (cx + hw / 2, cy + hh / 2),
            (cx, y + h),
            (cx - hw / 2, cy + hh / 2),
            (x, cy),
            (cx - hw / 2, cy - hh / 2),
        ]
    return [
        (x, y),
        (cx, y),
        (x + w, y),
        (x + w, cy),
        (x + w, y + h),
        (cx, y + h),
        (x, y + h),
        (x, cy),
    ]


def _box(shape: Shape) -> tuple[float, float, float, float]:
    w, h = SHAPE_SIZES.get(shape.kind, SHAPE_SIZES["rectangle"])
    return shape.x, shape.y, w, h


def _encircles(path: list[Point], closed: bool, shape: Shape) -> bool:
    if len(path) < 3:
        return False
    if not closed:
        xs, ys = [p[0] for p in path], [p[1] for p in path]
        size = max(max(xs) - min(xs), max(ys) - min(ys))
        if math.dist(path[0], path[-1]) > max(40.0, size / 3):
            return False
    x, y, w, h = _box(shape)
    if not _in_polygon((x + w / 2, y + h / 2), path):
        return False
    area = [p for p in _grid(x, y, w, h) if _inside(p, shape, 0.0)]
    return sum(_in_polygon(p, path) for p in area) >= ENCIRCLED_SHARE * len(area)


def _grid(x: float, y: float, w: float, h: float, n: int = 9) -> list[Point]:
    return [(x + w * (i + 0.5) / n, y + h * (j + 0.5) / n) for i in range(n) for j in range(n)]


def _in_polygon(point: Point, polygon: list[Point]) -> bool:
    """Ray casting; the polygon is closed from its last point back to its first."""
    px, py = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _touches(path: list[Point], closed: bool, shape: Shape, step: float = 4.0) -> bool:
    """Whether the stroke comes within ``TOUCH_MARGIN`` of the shape.

    Each segment is cut to the shape's box grown by the margin, then sampled every
    few pixels, so a fast stroke's long segments still count, and a huge one costs
    no more than a short one.
    """
    if len(path) < 2:
        return any(_inside(p, shape, TOUCH_MARGIN) for p in path)
    x, y, w, h = _box(shape)
    box = (x - TOUCH_MARGIN, y - TOUCH_MARGIN, x + w + TOUCH_MARGIN, y + h + TOUCH_MARGIN)
    for a, b in zip(path, path[1:] + (path[:1] if closed else []), strict=False):
        clipped = _clip(a, b, box)
        if clipped is None:
            continue
        a, b = clipped
        n = max(1, math.ceil(math.dist(a, b) / step))
        line = ((a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1))
        if any(_inside(p, shape, TOUCH_MARGIN) for p in line):
            return True
    return False


def _clip(a: Point, b: Point, box: tuple[float, float, float, float]) -> tuple[Point, Point] | None:
    """The part of segment ``a``-``b`` inside ``box`` (Liang-Barsky), or None if it misses it."""
    x0, y0, x1, y1 = box
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q < 0:
                return None
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return None
    return (a[0] + dx * t0, a[1] + dy * t0), (a[0] + dx * t1, a[1] + dy * t1)


def _inside(point: Point, shape: Shape, margin: float) -> bool:
    """Whether a point is inside the shape grown by ``margin`` on every side."""
    x, y, w, h = _box(shape)
    dx, dy = abs(point[0] - (x + w / 2)), abs(point[1] - (y + h / 2))
    hw, hh = w / 2 + margin, h / 2 + margin
    if shape.kind == "ellipse":
        return (dx / hw) ** 2 + (dy / hh) ** 2 <= 1
    if shape.kind == "diamond":
        return dx / hw + dy / hh <= 1
    return dx <= hw and dy <= hh


def _distance(point: Point, shape: Shape) -> float:
    """How far a point is from the shape's box (0 inside it)."""
    x, y, w, h = _box(shape)
    dx = max(x - point[0], 0.0, point[0] - (x + w))
    dy = max(y - point[1], 0.0, point[1] - (y + h))
    return math.hypot(dx, dy)
