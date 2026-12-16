from tizzai.live.leases import VoiceLease


def test_initial_lease_is_idle_at_epoch_zero():
    lease = VoiceLease()

    assert lease.holder is None
    assert lease.epoch == 0
    assert lease.snapshot() == {"holder": None, "epoch": 0, "state": "idle"}


def test_acquire_sets_holder_active_and_increments_epoch_from_one():
    lease = VoiceLease()

    snap = lease.acquire("dev_a")

    assert snap == {"holder": "dev_a", "epoch": 1, "state": "active"}
    assert lease.snapshot() == snap
    assert lease.is_current(1)
    assert not lease.is_current(0)


def test_release_matches_holder_and_epoch_and_keeps_epoch():
    lease = VoiceLease()
    lease.acquire("dev_a")

    assert lease.release("dev_a", 1) is True
    assert lease.snapshot() == {"holder": None, "epoch": 1, "state": "idle"}


def test_stale_release_is_ignored_after_new_acquire():
    lease = VoiceLease()
    lease.acquire("dev_a")
    lease.acquire("dev_b")

    assert lease.release("dev_a", 1) is False
    assert lease.snapshot() == {"holder": "dev_b", "epoch": 2, "state": "active"}


def test_release_with_wrong_device_is_ignored():
    lease = VoiceLease()
    lease.acquire("dev_a")

    assert lease.release("dev_b", 1) is False
    assert lease.snapshot() == {"holder": "dev_a", "epoch": 1, "state": "active"}


def test_double_release_is_false_the_second_time():
    lease = VoiceLease()
    lease.acquire("dev_a")

    assert lease.release("dev_a", 1) is True
    assert lease.release("dev_a", 1) is False
    assert lease.snapshot() == {"holder": None, "epoch": 1, "state": "idle"}


def test_release_on_idle_lease_is_false():
    lease = VoiceLease()

    assert lease.release("dev_a", 0) is False
    assert lease.release("dev_a", 1) is False
    assert lease.snapshot() == {"holder": None, "epoch": 0, "state": "idle"}


def test_epoch_is_monotonic_across_releases_and_reacquires():
    lease = VoiceLease()

    assert lease.acquire("dev_a")["epoch"] == 1
    assert lease.release("dev_a", 1) is True
    assert lease.acquire("dev_b")["epoch"] == 2
    assert lease.revoke(2) is True
    assert lease.acquire("dev_a")["epoch"] == 3


def test_revoke_only_clears_current_epoch():
    lease = VoiceLease()
    lease.acquire("dev_a")
    lease.acquire("dev_b")

    assert lease.revoke(1) is False
    assert lease.snapshot()["holder"] == "dev_b"
    assert lease.revoke(2) is True
    assert lease.snapshot() == {"holder": None, "epoch": 2, "state": "idle"}
    assert lease.revoke(2) is False


def test_release_holder_and_force_release_keep_epoch():
    lease = VoiceLease()
    lease.acquire("dev_a")

    assert lease.release_holder() is True
    assert lease.snapshot() == {"holder": None, "epoch": 1, "state": "idle"}
    assert lease.release_holder() is False

    lease.acquire("dev_b")
    assert lease.force_release() is True
    assert lease.snapshot() == {"holder": None, "epoch": 2, "state": "idle"}


def test_snapshot_is_a_fresh_copy():
    lease = VoiceLease()
    lease.acquire("dev_a")

    snap = lease.snapshot()
    snap["holder"] = "dev_b"
    snap["epoch"] = 99
    snap["state"] = "idle"

    assert lease.snapshot() == {"holder": "dev_a", "epoch": 1, "state": "active"}
