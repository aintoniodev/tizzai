"""Owner and device identity: pairing, capability tokens and signatures."""

import base64
import json
import stat
import time

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from tizzai.live.identity import (
    CAPABILITIES,
    IdentityError,
    IdentityStore,
)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_device_key():
    private_key = ec.generate_private_key(ec.SECP256R1())
    numbers = private_key.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "x": b64url(numbers.x.to_bytes(32, "big")),
        "y": b64url(numbers.y.to_bytes(32, "big")),
    }
    return private_key, jwk


def sign_raw(private_key: ec.EllipticCurvePrivateKey, message: bytes) -> str:
    der = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return b64url(raw)


def owner_private_key(state_dir) -> ec.EllipticCurvePrivateKey:
    data = json.loads((state_dir / "owner.json").read_text(encoding="utf-8"))
    d = base64.urlsafe_b64decode(data["private_key_jwk"]["d"] + "==")
    return ec.derive_private_key(int.from_bytes(d, "big"), ec.SECP256R1())


def sign_owner_token(state_dir, payload: dict) -> str:
    encoded = b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = sign_raw(owner_private_key(state_dir), encoded.encode("ascii"))
    return f"{encoded}.{signature}"


def paired_device(store: IdentityStore, *, name: str = "Laptop"):
    private_key, jwk = new_device_key()
    pairing = store.create_pairing()
    claimed = store.claim_pairing(pairing["token"], name=name, public_key_jwk=jwk)
    return private_key, jwk, claimed


def test_fresh_state_creates_owner_token_and_private_files(tmp_path):
    state_dir = tmp_path / "state"
    store = IdentityStore(state_dir)

    assert store.owner_id.startswith("own_")
    assert store.owner_public_jwk["kty"] == "EC"
    assert store.owner_public_jwk["crv"] == "P-256"
    assert len(store.owner_token) >= 32

    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    for name in ("owner.json", "devices.json", "owner_token"):
        path = state_dir / name
        assert path.exists()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    reopened = IdentityStore(state_dir)
    assert reopened.owner_id == store.owner_id
    assert reopened.owner_public_jwk == store.owner_public_jwk
    assert reopened.owner_token == store.owner_token


def test_environment_overrides_the_owner_token(tmp_path, monkeypatch):
    monkeypatch.setenv("TIZZAI_OWNER_TOKEN", "env-admin-token")
    store = IdentityStore(tmp_path / "state")
    assert store.owner_token == "env-admin-token"


def test_pairing_claim_produces_verifiable_token_and_device_signature(tmp_path):
    store = IdentityStore(tmp_path / "state")
    private_key, jwk = new_device_key()
    pairing = store.create_pairing(capabilities=["view", "voice"])

    assert pairing["token"]
    assert pairing["code"]
    assert pairing["code"] != pairing["token"]
    assert pairing["expires_at"] > time.time()
    assert pairing["capabilities"] == ["view", "voice"]

    claimed = store.claim_pairing(pairing["token"], name="Laptop", public_key_jwk=jwk)

    assert claimed["device_id"].startswith("dev_")
    assert claimed["capabilities"] == ["view", "voice"]
    assert claimed["owner"] == store.owner_id
    token = claimed["token"]

    claims = store.verify_token(token)
    assert claims is not None
    assert claims["v"] == 1
    assert claims["owner"] == store.owner_id
    assert claims["device"] == claimed["device_id"]
    assert claims["name"] == "Laptop"
    assert claims["public_key_jwk"] == jwk
    assert claims["capabilities"] == ["view", "voice"]
    assert isinstance(claims["iat"], int)
    assert isinstance(claims["exp"], int)
    assert claims["exp"] > claims["iat"]
    assert claims["exp"] - claims["iat"] == 30 * 24 * 60 * 60

    message = b"challenge-nonce"
    signature = sign_raw(private_key, message)
    assert store.verify_signature(claimed["device_id"], message, signature) is True
    assert store.verify_signature(claimed["device_id"], b"other", signature) is False
    assert (
        store.verify_signature(
            claimed["device_id"], message, sign_raw(new_device_key()[0], message)
        )
        is False
    )


def test_pairing_token_is_one_time_and_expires(tmp_path):
    store = IdentityStore(tmp_path / "state")
    pairing = store.create_pairing()
    _, first_jwk = new_device_key()
    store.claim_pairing(pairing["token"], name="First", public_key_jwk=first_jwk)

    _, second_jwk = new_device_key()
    with pytest.raises(IdentityError):
        store.claim_pairing(pairing["token"], name="Second", public_key_jwk=second_jwk)

    short = store.create_pairing(ttl=0.01)
    time.sleep(0.03)
    with pytest.raises(IdentityError):
        store.claim_pairing(short["token"], name="Late", public_key_jwk=second_jwk)

    with pytest.raises(IdentityError):
        store.claim_pairing("not-a-pairing-token", name="Bad", public_key_jwk=second_jwk)


def test_pairing_rejects_bad_capabilities(tmp_path):
    store = IdentityStore(tmp_path / "state")

    with pytest.raises(IdentityError):
        store.create_pairing(capabilities=["view", "admin"])
    with pytest.raises(IdentityError):
        store.create_pairing(capabilities="view")
    with pytest.raises(IdentityError):
        store.create_pairing(capabilities=[1])
    with pytest.raises(IdentityError):
        store.create_pairing(ttl=0)

    assert set(store.create_pairing()["capabilities"]) == set(CAPABILITIES)


def test_claim_rejects_bad_public_keys(tmp_path):
    store = IdentityStore(tmp_path / "state")
    pairing = store.create_pairing()

    with pytest.raises(IdentityError):
        store.claim_pairing(pairing["token"], name="Bad", public_key_jwk={"kty": "EC"})

    with pytest.raises(IdentityError):
        store.claim_pairing(
            pairing["token"],
            name="Bad",
            public_key_jwk={
                "kty": "EC",
                "crv": "P-384",
                "x": b64url(b"\x01" * 48),
                "y": b64url(b"\x02" * 48),
            },
        )

    with pytest.raises(IdentityError):
        store.claim_pairing(
            pairing["token"],
            name="Bad",
            public_key_jwk={
                "kty": "EC",
                "crv": "P-256",
                "x": b64url(b"\x00" * 32),
                "y": b64url(b"\x00" * 32),
            },
        )

    with pytest.raises(IdentityError):
        store.claim_pairing(
            pairing["token"],
            name="Bad",
            public_key_jwk={"kty": "EC", "crv": "P-256", "x": "!!", "y": "!!"},
        )

    # A failed claim leaves the pairing token live for a valid key.
    _, jwk = new_device_key()
    claimed = store.claim_pairing(pairing["token"], name="Good", public_key_jwk=jwk)
    assert claimed["device_id"].startswith("dev_")


def test_claiming_the_same_key_returns_the_active_device(tmp_path):
    store = IdentityStore(tmp_path / "state")
    private_key, jwk = new_device_key()

    first_pairing = store.create_pairing()
    first = store.claim_pairing(first_pairing["token"], name="Laptop", public_key_jwk=jwk)
    second_pairing = store.create_pairing()
    second = store.claim_pairing(second_pairing["token"], name="Laptop Again", public_key_jwk=jwk)

    assert second["device_id"] == first["device_id"]
    assert second["owner"] == first["owner"]
    assert second["token"] != first["token"]
    assert store.verify_token(second["token"]) is not None
    assert len(store.devices()) == 1
    assert store.verify_signature(first["device_id"], b"hello", sign_raw(private_key, b"hello"))


def test_revocation_invalidates_tokens_and_signatures(tmp_path):
    store = IdentityStore(tmp_path / "state")
    private_key, _, claimed = paired_device(store)
    device_id = claimed["device_id"]
    signature = sign_raw(private_key, b"nonce")
    assert store.verify_token(claimed["token"]) is not None
    assert store.verify_signature(device_id, b"nonce", signature) is True

    assert store.revoke(device_id) is True
    assert store.revoke(device_id) is True
    assert store.revoke("dev_unknown") is False
    assert store.verify_token(claimed["token"]) is None
    assert store.verify_signature(device_id, b"nonce", signature) is False

    devices = store.devices()
    assert len(devices) == 1
    assert devices[0]["id"] == device_id
    assert devices[0]["active"] is False
    assert "private_key_jwk" not in json.dumps(devices)
    assert "d" not in devices[0]["public_key_jwk"]


def test_tampered_or_expired_capability_tokens_are_refused(tmp_path):
    state_dir = tmp_path / "state"
    store = IdentityStore(state_dir)
    _, _, claimed = paired_device(store)
    token = claimed["token"]
    payload_segment, signature_segment = token.split(".")

    payload = json.loads(base64.urlsafe_b64decode(payload_segment + "==").decode("utf-8"))
    payload["name"] = "Tampered"
    payload["capabilities"] = ["view"]
    tampered_payload = b64url(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    assert store.verify_token(f"{tampered_payload}.{signature_segment}") is None
    assert store.verify_token(f"{payload_segment}.{signature_segment[:-2]}AA") is None
    assert store.verify_token(f"{token}.extra") is None
    assert store.verify_token("garbage") is None
    assert store.verify_token("é.bad") is None
    assert store.verify_token(None) is None
    assert store.verify_token("") is None

    expired = dict(payload)
    expired["iat"] = int(time.time()) - 100
    expired["exp"] = int(time.time()) - 10
    assert store.verify_token(sign_owner_token(state_dir, expired)) is None

    valid_future = dict(payload)
    valid_future["exp"] = int(time.time()) + 1000
    assert store.verify_token(sign_owner_token(state_dir, valid_future)) is not None

    foreign_owner = dict(valid_future)
    foreign_owner["owner"] = "own_other"
    assert store.verify_token(sign_owner_token(state_dir, foreign_owner)) is None

    wrong_version = dict(valid_future)
    wrong_version["v"] = 2
    assert store.verify_token(sign_owner_token(state_dir, wrong_version)) is None


def test_verify_signature_never_raises_on_malformed_input(tmp_path):
    store = IdentityStore(tmp_path / "state")
    private_key, _, claimed = paired_device(store)
    device_id = claimed["device_id"]
    valid = sign_raw(private_key, b"nonce")

    assert store.verify_signature(device_id, b"nonce", "") is False
    assert store.verify_signature(device_id, b"nonce", "not base64!") is False
    assert store.verify_signature(device_id, b"nonce", b64url(b"short")) is False
    assert store.verify_signature(device_id, b"nonce", valid + "=") is False
    assert store.verify_signature(device_id, b"nonce", None) is False
    assert store.verify_signature(device_id, b"nonce", "é" * 86) is False
    assert store.verify_signature(device_id, "not-bytes", valid) is False
    assert store.verify_signature("dev_unknown", b"nonce", valid) is False
    assert store.verify_signature(None, b"nonce", valid) is False


def test_state_persists_devices_and_revocation_across_reopen(tmp_path):
    state_dir = tmp_path / "state"
    store = IdentityStore(state_dir)
    private_key, jwk = new_device_key()
    pairing = store.create_pairing()
    claimed = store.claim_pairing(pairing["token"], name="Laptop", public_key_jwk=jwk)
    device_id = claimed["device_id"]
    token = claimed["token"]
    signature = sign_raw(private_key, b"reopen")

    reopened = IdentityStore(state_dir)
    assert reopened.owner_id == store.owner_id
    assert reopened.owner_token == store.owner_token
    assert reopened.devices() == store.devices()
    assert reopened.verify_token(token) is not None
    assert reopened.verify_signature(device_id, b"reopen", signature) is True

    assert reopened.revoke(device_id) is True
    again = IdentityStore(state_dir)
    assert again.devices()[0]["active"] is False
    assert again.verify_token(token) is None
    assert again.verify_signature(device_id, b"reopen", signature) is False

    _, second_jwk = new_device_key()
    second_pairing = again.create_pairing()
    second = again.claim_pairing(second_pairing["token"], name="Phone", public_key_jwk=second_jwk)
    assert second["device_id"] != device_id
    final = IdentityStore(state_dir)
    assert {d["id"] for d in final.devices()} == {device_id, second["device_id"]}
    assert all(isinstance(device, dict) for device in final.devices())


def test_pairing_tokens_are_shared_across_instances_and_codes_work(tmp_path):
    state_dir = tmp_path / "state"
    server = IdentityStore(state_dir)
    cli = IdentityStore(state_dir)
    _, jwk = new_device_key()

    pairing = cli.create_pairing(capabilities=["view", "voice"])
    claimed = server.claim_pairing(pairing["token"], name="iPad", public_key_jwk=jwk)
    assert claimed["capabilities"] == ["view", "voice"]
    assert server.verify_token(claimed["token"]) is not None
    with pytest.raises(IdentityError):
        server.claim_pairing(pairing["token"], name="Again", public_key_jwk=jwk)

    by_code = cli.create_pairing(capabilities=["view"])
    _, phone_jwk = new_device_key()
    phone = server.claim_pairing(by_code["code"], name="Phone", public_key_jwk=phone_jwk)
    assert phone["capabilities"] == ["view"]
    assert server.verify_token(phone["token"])["capabilities"] == ["view"]


def test_repairing_an_existing_key_updates_capabilities_and_invalidates_old_tokens(tmp_path):
    state_dir = tmp_path / "state"
    store = IdentityStore(state_dir)
    private_key, jwk = new_device_key()

    first_pairing = store.create_pairing()
    full = store.claim_pairing(first_pairing["token"], name="iPad", public_key_jwk=jwk)
    old_token = full["token"]
    assert set(store.verify_token(old_token)["capabilities"]) == set(CAPABILITIES)

    limited_pairing = store.create_pairing(capabilities=["view"])
    limited = store.claim_pairing(limited_pairing["token"], name="iPad", public_key_jwk=jwk)
    assert limited["device_id"] == full["device_id"]
    assert limited["capabilities"] == ["view"]
    assert store.verify_token(old_token) is None
    claims = store.verify_token(limited["token"])
    assert claims is not None and claims["capabilities"] == ["view"]
    # Signature proof still works for the same device key.
    assert store.verify_signature(full["device_id"], b"nonce", sign_raw(private_key, b"nonce"))

    assert store.revoke(full["device_id"]) is True
    assert store.verify_token(limited["token"]) is None
    third_pairing = store.create_pairing(capabilities=["view", "annotate"])
    third = store.claim_pairing(third_pairing["token"], name="iPad", public_key_jwk=jwk)
    assert third["device_id"] == full["device_id"]
    assert store.verify_token(limited["token"]) is None
    assert store.verify_token(third["token"])["capabilities"] == ["view", "annotate"]
