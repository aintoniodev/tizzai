"""The board protocol: an ordered stream of board operations from the server to the devices.

Every operation carries a sequence number, and the server is the source of truth.
Operations travel as RTVI server messages; in the browser they arrive as
``{label: "rtvi-ai", type: "server-message", data: <message>}``, where ``message``
is what :meth:`Board.add_shape` returns, for example::

    {"type": "board-op", "seq": 1, "op": "add-shape",
     "shape": {"id": "juez", "kind": "ellipse", "label": "Juez", "x": 460, "y": 160}}

Later tickets add the other operations (connect, signal, clear, cross out,
move the view, freeze, annotations) and snapshots for devices that reconnect.
"""

from dataclasses import asdict

from tizzai.lesson import Shape

BOARD_OP = "board-op"


class Board:
    """The server's copy of the board: the operations applied so far, in order."""

    def __init__(self) -> None:
        self.ops: list[dict] = []

    def add_shape(self, shape: Shape) -> dict:
        return self._append({"op": "add-shape", "shape": asdict(shape)})

    def fit_board(self) -> dict:
        """Move the view so that the whole board fits on screen."""
        return self._append({"op": "fit-board"})

    def _append(self, op: dict) -> dict:
        message = {"type": BOARD_OP, "seq": len(self.ops) + 1, **op}
        self.ops.append(message)
        return message
