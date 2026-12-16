"""The shared session clock: monotonic protocol seconds since construction."""

import time
from collections.abc import Callable


class SessionClock:
    """A host-wide monotonic clock counting seconds since it was constructed.

    The value never goes backwards, even if the underlying monotonic source
    stalls or is replaced by a test double.
    """

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._zero = float(monotonic())
        self._last = 0.0

    def now(self) -> float:
        elapsed = float(self._monotonic()) - self._zero
        if elapsed > self._last:
            self._last = elapsed
        return self._last
