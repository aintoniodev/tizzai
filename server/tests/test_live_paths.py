from tizzai.live.paths import PathCandidate, choose_path


def test_returns_none_for_no_candidates():
    assert choose_path([]) is None


def test_returns_none_when_all_unhealthy():
    candidates = [
        PathCandidate("local", "http://local", rtt_ms=1),
        PathCandidate("relay", "https://relay", rtt_ms=2),
    ]
    for candidate in candidates:
        candidate.healthy = False

    assert choose_path(candidates) is None


def test_skips_unhealthy_candidates():
    unhealthy = PathCandidate("local", "http://local", rtt_ms=1, healthy=False)
    healthy = PathCandidate("relay", "https://relay", rtt_ms=50)

    assert choose_path([unhealthy, healthy]) is healthy


def test_local_and_direct_beat_relay_even_with_worse_rtt():
    relay = PathCandidate("relay", "https://relay", rtt_ms=5)
    direct = PathCandidate("direct", "https://direct", rtt_ms=80)
    local = PathCandidate("local", "http://local", rtt_ms=90)

    assert choose_path([relay, direct, local]) is local
    assert choose_path([relay, direct]) is direct


def test_relay_beats_origin():
    origin = PathCandidate("origin", "https://origin", rtt_ms=1)
    relay = PathCandidate("relay", "https://relay", rtt_ms=500)

    assert choose_path([origin, relay]) is relay


def test_lower_rtt_wins_within_same_priority():
    slow = PathCandidate("direct", "https://slow", rtt_ms=50)
    fast = PathCandidate("local", "http://fast", rtt_ms=10)
    medium = PathCandidate("local", "http://medium", rtt_ms=30)

    assert choose_path([slow, medium, fast]) is fast


def test_unknown_rtt_lasts_within_same_priority():
    unknown = PathCandidate("relay", "https://unknown", rtt_ms=None)
    measured = PathCandidate("relay", "https://measured", rtt_ms=200)

    assert choose_path([unknown, measured]) is measured
    assert choose_path([unknown]) is unknown


def test_equal_priority_and_rtt_tie_breaks_by_original_order():
    first = PathCandidate("direct", "https://first", rtt_ms=20)
    second = PathCandidate("direct", "https://second", rtt_ms=20)
    third = PathCandidate("direct", "https://third", rtt_ms=20)

    assert choose_path([first, second, third]) is first
    assert choose_path([second, first]) is second


def test_explicit_priority_overrides_kind_order():
    relay = PathCandidate("relay", "https://relay", rtt_ms=1, priority=1)
    local = PathCandidate("local", "http://local", rtt_ms=50, priority=5)

    assert choose_path([local, relay]) is relay


def test_unknown_kind_is_still_selectable_when_healthy():
    unknown = PathCandidate("carrier-pigeon", "pigeon://x", rtt_ms=10)
    known = PathCandidate("origin", "https://origin", rtt_ms=999)

    assert choose_path([unknown, known]) is known
    assert choose_path([unknown]) is unknown
