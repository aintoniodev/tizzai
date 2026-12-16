"""The voice lease: one holder at a time, fenced by a monotonically increasing epoch."""

from typing import Any


class VoiceLease:
    """At most one device holds the voice, and every grant advances the epoch.

    A release or revoke names the epoch it was issued against, so a stale
    holder cannot free a lease that has since moved to another device.
    """

    def __init__(self) -> None:
        self.holder: str | None = None
        self.epoch: int = 0

    @property
    def state(self) -> str:
        return "active" if self.holder is not None else "idle"

    def snapshot(self) -> dict[str, Any]:
        return {"holder": self.holder, "epoch": self.epoch, "state": self.state}

    def is_current(self, epoch: int) -> bool:
        """Whether ``epoch`` names the lease that is currently held."""
        return self.holder is not None and self.epoch == epoch

    def acquire(self, device: str) -> dict[str, Any]:
        """Give the voice to ``device``, advancing the epoch, and return a snapshot."""
        self.epoch += 1
        self.holder = device
        return self.snapshot()

    def release(self, device: str, epoch: int) -> bool:
        """Release the lease only if both holder and epoch match."""
        if self.holder != device or self.epoch != epoch:
            return False
        self.holder = None
        return True

    def revoke(self, epoch: int) -> bool:
        """Force-release the lease only if it is currently at ``epoch``."""
        if not self.is_current(epoch):
            return False
        self.holder = None
        return True

    def release_holder(self) -> bool:
        """Force-release whoever holds the lease, keeping the epoch."""
        if self.holder is None:
            return False
        self.holder = None
        return True

    def force_release(self) -> bool:
        """Alias for :meth:`release_holder`."""
        return self.release_holder()
