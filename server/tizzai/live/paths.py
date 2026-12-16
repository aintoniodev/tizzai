"""Path candidates and the deterministic path-selection seam."""

from collections.abc import Iterable
from dataclasses import dataclass

KIND_PRIORITY: dict[str, int] = {
    "local": 0,
    "direct": 1,
    "relay": 2,
    "origin": 3,
}
UNKNOWN_PRIORITY = 99


@dataclass
class PathCandidate:
    kind: str
    url: str
    rtt_ms: float | None = None
    healthy: bool = True
    priority: int | None = None

    def effective_priority(self) -> int:
        if self.priority is not None:
            return self.priority
        return KIND_PRIORITY.get(self.kind, UNKNOWN_PRIORITY)


def choose_path(candidates: Iterable[PathCandidate]) -> PathCandidate | None:
    """Pick the best healthy candidate, or ``None`` if there is none.

    Preference is by effective priority (local/direct before relay before
    origin), then lower measured round-trip time with unknown RTT last, then
    original order.
    """
    best: PathCandidate | None = None
    best_key: tuple[int, bool, float, int] | None = None
    for index, candidate in enumerate(candidates):
        if not candidate.healthy:
            continue
        rtt = candidate.rtt_ms
        key = (
            candidate.effective_priority(),
            rtt is None,
            float(rtt) if rtt is not None else 0.0,
            index,
        )
        if best_key is None or key < best_key:
            best = candidate
            best_key = key
    return best
