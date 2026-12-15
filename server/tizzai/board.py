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
- ``freeze``: ``reason`` (interruption or pause). The board stops animating: a
  stroke being drawn ends at once, and nothing moves until ``unfreeze``.
- ``unfreeze``: the board animates again.

Operations that name a shape need it on the board already; the server refuses
the others (:class:`BoardError`). Later tickets add annotations.

A device that connects or reconnects first gets a snapshot, then the live
operations (see :mod:`tizzai.host`)::

    {"type": "board-snapshot", "seq": 2, "ops": [<board-op 1>, <board-op 2>]}

The snapshot is the operations applied so far, in order: a device rebuilds the
board by applying them, without animation, then applies live operations from
``seq + 1`` on. Any operation added through :meth:`Board._append` (new tutor
operations, learner annotations) is in the snapshot with no change here.

Operations reach every device over the board WebSocket, and the voice device
also gets them as RTVI server messages; devices apply each ``seq`` once.
"""

from collections.abc import Callable
from dataclasses import asdict

from tizzai.lesson import Shape

BOARD_OP = "board-op"
BOARD_SNAPSHOT = "board-snapshot"


SIGNAL_MARKS = ("circle", "underline", "pointer")
FREEZE_REASONS = ("interruption", "pause")


class BoardError(ValueError):
    """A board operation the board cannot take, such as a signal on a shape not drawn yet."""


class Board:
    """The server's copy of the board: the operations applied so far, in order."""

    def __init__(self) -> None:
        self.ops: list[dict] = []
        self.shapes: dict[str, Shape] = {}
        self.crossed_out: set[str] = set()
        self.arrows: set[str] = set()
        self._listeners: list[Callable[[dict], None]] = []

    @property
    def seq(self) -> int:
        """The sequence number of the last operation; 0 for an empty board."""
        return len(self.ops)

    def snapshot(self) -> dict:
        return {"type": BOARD_SNAPSHOT, "seq": self.seq, "ops": list(self.ops)}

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

    def _require_shape(self, shape_id: str) -> None:
        if shape_id not in self.shapes:
            raise BoardError(f"shape {shape_id!r} is not on the board")

    def _append(self, op: dict) -> dict:
        message = {"type": BOARD_OP, "seq": self.seq + 1, **op}
        self.ops.append(message)
        for listener in self._listeners:
            listener(message)
        return message
