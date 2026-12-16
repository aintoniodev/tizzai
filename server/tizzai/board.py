"""The board protocol: an ordered stream of board operations from the server to the devices.

Every operation carries a sequence number, and the server is the source of truth.
A board operation looks like::

    {"type": "board-op", "seq": 1, "op": "add-shape",
     "shape": {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}}

The other operations, with the fields they carry besides ``type`` and ``seq``:

- ``signal``: ``shape_id``, ``mark`` (circle, underline or pointer). It replaces
  any earlier signal; there is at most one on the board.
- ``clear-signal``: takes the signal off the board.
- ``cross-out``: ``shape_id``. The shape stays, crossed out.
- ``connect``: ``arrow`` = ``{id: "<from>-><to>", from, to, label}``; ``label``
  may be null.
- ``move-view``: ``shape_id``, the shape every device brings into view.
- ``fit-board``: every device moves its view so that the whole board fits on
  screen (the recap).
- ``annotation-added``: ``element``, a learner's mark as an Excalidraw element
  (freedraw, line, arrow, rectangle, ellipse, diamond or text). The server marks
  it ``customData.by = "learner"`` and gives it the learner's colour, so it can
  be told apart from the tutor's shapes. A mark added again under the same id
  replaces the earlier one (the learner moved or changed it).
- ``annotation-removed``: ``id``, a learner's mark taken off the board.
- ``freeze``: ``reason`` (interruption or pause). The board stops animating: a
  stroke being drawn ends at once, and nothing moves until ``unfreeze``.
- ``unfreeze``: the board animates again.

Operations that name a shape need it on the board already; the server refuses
the others (:class:`BoardError`), and so it refuses a mark it cannot read,
whose id is the tutor's (a shape of the lesson or an arrow, drawn yet or not),
or that reaches more than ``MAX_COORDINATE`` from the origin.

A device that connects or reconnects first gets a snapshot, then the live
operations (see :mod:`tizzai.host`)::

    {"type": "board-snapshot", "seq": 2, "ops": [<board-op 1>, <board-op 2>]}

A session's board names it: ``session`` (the session's id) is in its snapshot and
in every operation, and ``null`` in the empty board's snapshot when no session runs.
Every session numbers its operations from 1, so after a lesson switch a device
drops an operation of the old session still on its way.

The snapshot is the operations applied so far, in order: a device rebuilds the
board by applying them, without animation, then applies live operations from
``seq + 1`` on. Any operation added through :meth:`Board._append` (new tutor
operations, learner annotations) is in the snapshot with no change here.

Operations reach every device over the board WebSocket, and the voice device
also gets them as RTVI server messages; devices apply each ``seq`` once.
"""

import math
from collections.abc import Callable, Iterable
from dataclasses import asdict

from tizzai.annotation import KINDS as ANNOTATION_KINDS
from tizzai.annotation import LINEAR
from tizzai.lesson import Shape

BOARD_OP = "board-op"
BOARD_SNAPSHOT = "board-snapshot"


SIGNAL_MARKS = ("circle", "underline", "pointer")
FREEZE_REASONS = ("interruption", "pause")

LEARNER = "learner"
# The learner's ink: blue, apart from the tutor's dark ink, orange signal and red cross.
LEARNER_COLOR = "#1971c2"
_TUTOR_PREFIXES = ("cross:", "signal:")
_MAX_POINTS = 10_000
# How far from the origin a mark may reach, in scene pixels: far beyond any board,
# and small enough that perceiving the mark stays cheap.
MAX_COORDINATE = 100_000.0


class BoardError(ValueError):
    """A board operation the board cannot take, such as a signal on a shape not drawn yet."""


class Board:
    """The server's copy of the board: the operations applied so far, in order."""

    def __init__(self, session: str | None = None, tutor_ids: Iterable[str] = ()) -> None:
        """``tutor_ids`` are the ids the tutor may draw later (the lesson's shapes):
        a learner mark cannot take one, or the board would hold two elements with it."""
        self.session = session
        self._reserved = set(tutor_ids)
        self.ops: list[dict] = []
        self.shapes: dict[str, Shape] = {}
        self.crossed_out: set[str] = set()
        self.arrows: set[str] = set()
        self.annotations: dict[str, dict] = {}  # the learner's marks on the board, by id
        self._listeners: list[Callable[[dict], None]] = []

    @property
    def seq(self) -> int:
        """The sequence number of the last operation; 0 for an empty board."""
        return len(self.ops)

    def snapshot(self) -> dict:
        return {"type": BOARD_SNAPSHOT, **self._of(), "seq": self.seq, "ops": list(self.ops)}

    def listen(self, listener: Callable[[dict], None]) -> None:
        """Call ``listener`` with each operation from now on, as it is applied."""
        self._listeners.append(listener)

    def add_shape(self, shape: Shape) -> dict:
        self.shapes[shape.id] = shape
        return self._append({"op": "add-shape", "shape": asdict(shape)})

    def signal(self, shape_id: str, mark: str = "circle") -> dict:
        """Point at a shape on the board; the new signal replaces any earlier one."""
        self._require_shape(shape_id)
        if mark not in SIGNAL_MARKS:
            raise BoardError(f"no signal mark {mark!r}; use one of {', '.join(SIGNAL_MARKS)}")
        return self._append({"op": "signal", "shape_id": shape_id, "mark": mark})

    @property
    def signal_on(self) -> str | None:
        """The shape under the signal, if there is a signal."""
        for op in reversed(self.ops):
            if op["op"] == "signal":
                return op["shape_id"]
            if op["op"] == "clear-signal":
                return None
        return None

    def clear_signal(self) -> dict:
        if self.signal_on is None:
            raise BoardError("there is no signal to clear")
        return self._append({"op": "clear-signal"})

    def cross_out(self, shape_id: str) -> dict:
        """Strike out a shape whose idea is rejected; it stays on the board, crossed out."""
        self._require_shape(shape_id)
        if shape_id in self.crossed_out:
            raise BoardError(f"shape {shape_id!r} is already crossed out")
        self.crossed_out.add(shape_id)
        return self._append({"op": "cross-out", "shape_id": shape_id})

    def connect(self, from_id: str, to_id: str, label: str | None = None) -> dict:
        """Draw an arrow from one shape on the board to another, maybe labelled."""
        self._require_shape(from_id)
        self._require_shape(to_id)
        if from_id == to_id:
            raise BoardError("an arrow needs two different shapes")
        arrow_id = f"{from_id}->{to_id}"
        if arrow_id in self.arrows:
            raise BoardError(f"there is already an arrow from {from_id!r} to {to_id!r}")
        self.arrows.add(arrow_id)
        arrow = {"id": arrow_id, "from": from_id, "to": to_id, "label": label or None}
        return self._append({"op": "connect", "arrow": arrow})

    def move_view(self, shape_id: str) -> dict:
        """Bring a shape on the board into view on every device."""
        self._require_shape(shape_id)
        return self._append({"op": "move-view", "shape_id": shape_id})

    def fit_board(self) -> dict:
        """Move the view so that the whole board fits on screen."""
        return self._append({"op": "fit-board"})

    def annotate(self, element: dict) -> dict:
        """Put a learner's mark on the board, or replace the mark with the same id."""
        element = _learner_mark(element, self._tutor_ids())
        self.annotations[element["id"]] = element
        return self._append({"op": "annotation-added", "element": element})

    def erase(self, annotation_id: str) -> dict:
        """Take a learner's mark off the board."""
        if annotation_id not in self.annotations:
            raise BoardError(f"there is no learner mark {annotation_id!r} on the board")
        del self.annotations[annotation_id]
        return self._append({"op": "annotation-removed", "id": annotation_id})

    def _tutor_ids(self) -> set[str]:
        return set(self.shapes) | self.arrows | self._reserved

    @property
    def frozen(self) -> str | None:
        """Why the board is frozen (interruption or pause), or None if it is not."""
        for op in reversed(self.ops):
            if op["op"] == "freeze":
                return op["reason"]
            if op["op"] == "unfreeze":
                return None
        return None

    def freeze(self, reason: str) -> dict:
        """Stop the board animating on every device, until :meth:`unfreeze`."""
        if reason not in FREEZE_REASONS:
            raise BoardError(f"no freeze reason {reason!r}")
        return self._append({"op": "freeze", "reason": reason})

    def unfreeze(self) -> dict:
        if self.frozen is None:
            raise BoardError("the board is not frozen")
        return self._append({"op": "unfreeze"})

    def _of(self) -> dict:
        return {"session": self.session} if self.session is not None else {}

    def _require_shape(self, shape_id: str) -> None:
        if shape_id not in self.shapes:
            raise BoardError(f"shape {shape_id!r} is not on the board")

    def _append(self, op: dict) -> dict:
        message = {"type": BOARD_OP, **self._of(), "seq": self.seq + 1, **op}
        self.ops.append(message)
        for listener in self._listeners:
            listener(message)
        return message


def _learner_mark(element: object, tutor_ids: set[str]) -> dict:
    """A device's mark, checked and made the learner's; raises BoardError if it cannot be read."""
    if not isinstance(element, dict):
        raise BoardError("a learner mark is an Excalidraw element")
    mark_id = element.get("id")
    if not isinstance(mark_id, str) or not mark_id or len(mark_id) > 100:
        raise BoardError("a learner mark needs an id")
    # An arrow's id is "<from>-><to>", whether the tutor has drawn it yet or not.
    if mark_id in tutor_ids or mark_id.startswith(_TUTOR_PREFIXES) or "->" in mark_id:
        raise BoardError(f"{mark_id!r} is the tutor's, not a learner mark")
    if element.get("type") not in ANNOTATION_KINDS:
        raise BoardError(f"a learner mark cannot be a {element.get('type')!r}")
    for key in ("x", "y", "width", "height"):
        if not _number(element.get(key, 0)):
            raise BoardError(f"a learner mark's {key} must be a number")
        if abs(element.get(key, 0)) > MAX_COORDINATE:
            raise BoardError(f"a learner mark's {key} is off the board")
    if element["type"] in LINEAR:
        points = element.get("points")
        if (
            not isinstance(points, list)
            or not 0 < len(points) <= _MAX_POINTS
            or not all(isinstance(p, list) and len(p) == 2 and all(map(_number, p)) for p in points)
        ):
            raise BoardError("a learner stroke needs its points")
        if any(
            abs(element.get(k, 0) + v) > MAX_COORDINATE
            for p in points
            for k, v in zip("xy", p, strict=True)
        ):
            raise BoardError("a learner stroke reaches off the board")
    if element["type"] == "text" and not isinstance(element.get("text", ""), str):
        raise BoardError("a learner text needs its text")
    # A text the learner typed into a tutor shape stays where it is, unbound.
    return {
        **element,
        "strokeColor": LEARNER_COLOR,
        "customData": {"by": LEARNER},
        "isDeleted": False,
        **({"containerId": None} if element.get("containerId") else {}),
    }


def _number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
