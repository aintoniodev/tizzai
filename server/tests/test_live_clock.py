import time

import pytest

from tizzai.live.clock import SessionClock


class FakeMonotonic:
    def __init__(self, value: float = 100.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def test_starts_at_zero_and_counts_elapsed_seconds():
    source = FakeMonotonic(100.0)
    clock = SessionClock(monotonic=source)

    assert clock.now() == 0.0
    source.value = 100.25
    assert clock.now() == pytest.approx(0.25)
    source.value = 101.5
    assert clock.now() == pytest.approx(1.5)


def test_never_goes_backwards_when_source_regresses():
    source = FakeMonotonic(10.0)
    clock = SessionClock(monotonic=source)

    source.value = 10.1
    assert clock.now() == pytest.approx(0.1)
    source.value = 10.05
    assert clock.now() == pytest.approx(0.1)
    source.value = 10.2
    assert clock.now() == pytest.approx(0.2)


def test_real_clock_is_monotonic():
    clock = SessionClock()
    first = clock.now()
    time.sleep(0.01)
    second = clock.now()

    assert first >= 0.0
    assert isinstance(first, float)
    assert isinstance(second, float)
    assert second >= first
