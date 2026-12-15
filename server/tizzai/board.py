"""The board protocol: an ordered stream of board operations from the server to the devices.

Every operation carries a sequence number, and the server is the source of truth.
A board operation looks like::

    {"type": "board-op", "seq": 1, "op": "add-shape",
     "shape": {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}}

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


class Board:
    """The server's copy of the board: the operations applied so far, in order."""

    def __init__(self) -> None:
        self.ops: list[dict] = []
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
        return self._append({"op": "add-shape", "shape": asdict(shape)})

    def _append(self, op: dict) -> dict:
        message = {"type": BOARD_OP, "seq": self.seq + 1, **op}
        self.ops.append(message)
        for listener in self._listeners:
            listener(message)
        return message
