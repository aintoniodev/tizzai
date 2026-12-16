"""Owner and device identity for the Live Session Protocol (ADR-0006)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

CAPABILITIES = ("view", "annotate", "control", "voice")
CAPABILITY_TOKEN_TTL = 30 * 24 * 60 * 60
PAIRING_TTL = 300.0

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class IdentityError(Exception):
    """Raised when an identity, pairing or key operation is invalid."""


@dataclass
class DeviceRecord:
    id: str
    name: str
    public_key_jwk: dict
    capabilities: list[str]
    active: bool
    created_at: float
    generation: int = 0

    def public_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "public_key_jwk": dict(self.public_key_jwk),
            "capabilities": list(self.capabilities),
            "active": self.active,
            "created_at": self.created_at,
            "generation": self.generation,
        }

    @classmethod
    def from_dict(cls, data: dict) -> DeviceRecord:
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            public_key_jwk=dict(data["public_key_jwk"]),
            capabilities=list(data["capabilities"]),
            active=bool(data["active"]),
            created_at=float(data["created_at"]),
            generation=int(data.get("generation", 0)),
        )


@dataclass
class _Pairing:
    token: str
    code: str
    expires_at: float
    capabilities: list[str]
    used: bool = field(default=False)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value or not _B64URL_RE.fullmatch(value):
        raise ValueError("invalid base64url")
    if len(value) % 4 == 1:
        raise ValueError("invalid base64url length")
    padded = value + "=" * (-len(value) % 4)
    data = base64.urlsafe_b64decode(padded.encode("ascii"))
    if _b64url_encode(data) != value:
        raise ValueError("non-canonical base64url")
    return data


def _canonical_jwk_json(jwk: dict) -> bytes:
    return json.dumps(jwk, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _public_jwk_from_key(public_key: ec.EllipticCurvePublicKey) -> dict:
    numbers = public_key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url_encode(numbers.x.to_bytes(32, "big")),
        "y": _b64url_encode(numbers.y.to_bytes(32, "big")),
    }


def _private_jwk_from_key(private_key: ec.EllipticCurvePrivateKey, public_jwk: dict) -> dict:
    d = private_key.private_numbers().private_value
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": public_jwk["x"],
        "y": public_jwk["y"],
        "d": _b64url_encode(d.to_bytes(32, "big")),
    }


def _validate_public_jwk(jwk: Any) -> tuple[dict, ec.EllipticCurvePublicKey]:
    if not isinstance(jwk, dict):
        raise IdentityError("public key must be a JWK object")
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise IdentityError("public key must be an EC P-256 JWK")
    x_value = jwk.get("x")
    y_value = jwk.get("y")
    if not isinstance(x_value, str) or not isinstance(y_value, str):
        raise IdentityError("public key JWK must have x and y coordinates")
    try:
        x_bytes = _b64url_decode(x_value)
        y_bytes = _b64url_decode(y_value)
    except ValueError as exc:
        raise IdentityError("public key JWK has invalid coordinates") from exc
    if len(x_bytes) != 32 or len(y_bytes) != 32:
        raise IdentityError("public key JWK coordinates must be 32 bytes")
    try:
        public_key = ec.EllipticCurvePublicNumbers(
            int.from_bytes(x_bytes, "big"),
            int.from_bytes(y_bytes, "big"),
            ec.SECP256R1(),
        ).public_key()
    except Exception as exc:
        raise IdentityError("public key is not a valid P-256 point") from exc
    canonical = {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url_encode(x_bytes),
        "y": _b64url_encode(y_bytes),
    }
    return canonical, public_key


def _private_key_from_jwk(jwk: Any) -> ec.EllipticCurvePrivateKey:
    if not isinstance(jwk, dict):
        raise IdentityError("private key must be a JWK object")
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise IdentityError("private key must be an EC P-256 JWK")
    d_value = jwk.get("d")
    if not isinstance(d_value, str):
        raise IdentityError("private key JWK must have d")
    try:
        d_bytes = _b64url_decode(d_value)
    except ValueError as exc:
        raise IdentityError("private key JWK has invalid d") from exc
    if len(d_bytes) != 32:
        raise IdentityError("private key scalar must be 32 bytes")
    try:
        return ec.derive_private_key(int.from_bytes(d_bytes, "big"), ec.SECP256R1())
    except Exception as exc:
        raise IdentityError("private key is not a valid P-256 scalar") from exc


def _sign_es256(private_key: ec.EllipticCurvePrivateKey, data: bytes) -> str:
    der = private_key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return _b64url_encode(raw)


def _verify_es256(
    public_key: ec.EllipticCurvePublicKey, data: bytes, signature_b64url: str
) -> bool:
    try:
        raw = _b64url_decode(signature_b64url)
        if len(raw) != 64:
            return False
        r = int.from_bytes(raw[:32], "big")
        s = int.from_bytes(raw[32:], "big")
        der = encode_dss_signature(r, s)
        public_key.verify(der, data, ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False


def _canonical_public_jwk_copy(jwk: dict) -> dict:
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": jwk["x"],
        "y": jwk["y"],
    }


def _hash_id(prefix: str, public_jwk: dict, length: int | None = None) -> str:
    digest = hashlib.sha256(_canonical_jwk_json(public_jwk)).digest()
    encoded = _b64url_encode(digest)
    if length is not None:
        encoded = encoded[:length]
    return f"{prefix}{encoded}"


def _write_private_file(path: Path, content: bytes) -> None:
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


class IdentityStore:
    def __init__(
        self,
        state_dir: Path | str | None = None,
        *,
        owner_token: str | None = None,
    ) -> None:
        if state_dir is None:
            env_dir = os.environ.get("TIZZAI_STATE_DIR")
            state_dir = Path(env_dir).expanduser() if env_dir else Path.home() / ".tizzai"
        self.state_dir = Path(state_dir).expanduser()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.state_dir, 0o700)

        self._pairings_dir = self.state_dir / "pairings"
        self._pairings_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._pairings_dir, 0o700)

        self._owner_path = self.state_dir / "owner.json"
        self._devices_path = self.state_dir / "devices.json"
        self._owner_token_path = self.state_dir / "owner_token"

        self._load_or_create_owner()
        self._load_or_create_devices()
        self._load_or_create_owner_token(owner_token)

    # --- owner -----------------------------------------------------------

    def _load_or_create_owner(self) -> None:
        if self._owner_path.exists():
            os.chmod(self._owner_path, 0o600)
            try:
                data = json.loads(self._owner_path.read_text(encoding="utf-8"))
                private_key = _private_key_from_jwk(data.get("private_key_jwk"))
                public_jwk = _public_jwk_from_key(private_key.public_key())
                owner_id = _hash_id("own_", public_jwk, 16)
            except IdentityError:
                raise
            except Exception as exc:
                raise IdentityError("owner.json is malformed") from exc
            self._owner_private_key = private_key
            self._owner_public_jwk = public_jwk
            self._owner_id = owner_id
            return

        private_key = ec.generate_private_key(ec.SECP256R1())
        public_jwk = _public_jwk_from_key(private_key.public_key())
        private_jwk = _private_jwk_from_key(private_key, public_jwk)
        owner_id = _hash_id("own_", public_jwk, 16)
        data = {
            "owner_id": owner_id,
            "public_key_jwk": public_jwk,
            "private_key_jwk": private_jwk,
        }
        _write_private_file(
            self._owner_path,
            (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        self._owner_private_key = private_key
        self._owner_public_jwk = public_jwk
        self._owner_id = owner_id

    def _load_or_create_devices(self) -> None:
        if self._devices_path.exists():
            os.chmod(self._devices_path, 0o600)
            try:
                raw = json.loads(self._devices_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw = raw.get("devices", [])
                records = [DeviceRecord.from_dict(item) for item in raw]
            except Exception as exc:
                raise IdentityError("devices.json is malformed") from exc
            self._devices = {record.id: record for record in records}
            return
        self._devices: dict[str, DeviceRecord] = {}
        self._save_devices()

    def _save_devices(self) -> None:
        payload = [record.public_dict() for record in self._devices.values()]
        _write_private_file(
            self._devices_path,
            (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )

    def _load_or_create_owner_token(self, owner_token: str | None) -> None:
        env_token = os.environ.get("TIZZAI_OWNER_TOKEN") or None
        persisted = ""
        if self._owner_token_path.exists():
            os.chmod(self._owner_token_path, 0o600)
            persisted = self._owner_token_path.read_text(encoding="utf-8").strip()
        if not persisted:
            persisted = owner_token or env_token or secrets.token_urlsafe(32)
            _write_private_file(self._owner_token_path, (persisted + "\n").encode("utf-8"))
        self._owner_token = owner_token or env_token or persisted

    @property
    def owner_id(self) -> str:
        return self._owner_id

    @property
    def owner_token(self) -> str:
        return self._owner_token

    @property
    def owner_public_jwk(self) -> dict:
        return _canonical_public_jwk_copy(self._owner_public_jwk)

    # --- pairing ---------------------------------------------------------

    def _validate_capabilities(self, capabilities: Sequence[str] | None) -> list[str]:
        if capabilities is None:
            return list(CAPABILITIES)
        if isinstance(capabilities, (str, bytes)) or not isinstance(capabilities, Sequence):
            raise IdentityError("capabilities must be a sequence of known capabilities")
        requested: set[str] = set()
        for capability in capabilities:
            if not isinstance(capability, str) or capability not in CAPABILITIES:
                raise IdentityError(f"unknown capability: {capability!r}")
            requested.add(capability)
        return [item for item in CAPABILITIES if item in requested]

    def _pairing_path(self, token: str) -> Path:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return self._pairings_dir / f"{digest}.json"

    def _pairing_files(self) -> list[Path]:
        return sorted(self._pairings_dir.glob("*.json"))

    def _read_pairing_file(self, path: Path) -> _Pairing | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            capabilities = self._validate_capabilities(data.get("capabilities"))
            return _Pairing(
                token=str(data["token"]),
                code=str(data["code"]),
                expires_at=float(data["expires_at"]),
                capabilities=capabilities,
            )
        except Exception:
            return None

    def _new_code(self) -> str:
        existing: set[str] = set()
        for path in self._pairing_files():
            pairing = self._read_pairing_file(path)
            if pairing is not None:
                existing.add(pairing.code)
        while True:
            code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(10))
            if code not in existing:
                return code

    def create_pairing(
        self, *, capabilities: Sequence[str] | None = None, ttl: float = PAIRING_TTL
    ) -> dict:
        caps = self._validate_capabilities(capabilities)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
            raise IdentityError("ttl must be a number of seconds")
        if not math.isfinite(ttl) or ttl <= 0:
            raise IdentityError("ttl must be positive")
        now = time.time()
        expires_at = now + float(ttl)
        # Pairing records live on disk so a CLI pairing link works in the running server.
        for path in self._pairing_files():
            pairing = self._read_pairing_file(path)
            if pairing is not None and pairing.expires_at <= now:
                path.unlink(missing_ok=True)
                path.with_suffix(".used").unlink(missing_ok=True)
        token = secrets.token_urlsafe(32)
        while self._pairing_path(token).exists():
            token = secrets.token_urlsafe(32)
        code = self._new_code()
        record = {
            "token": token,
            "code": code,
            "expires_at": expires_at,
            "capabilities": caps,
        }
        _write_private_file(
            self._pairing_path(token),
            (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        return {
            "token": token,
            "code": code,
            "expires_at": expires_at,
            "capabilities": list(caps),
        }

    def _consume_pairing(self, token: Any) -> _Pairing:
        if not isinstance(token, str) or not token:
            raise IdentityError("invalid pairing token")
        path: Path | None = self._pairing_path(token)
        if not path.exists():
            # A short display code names a pairing file; find it by scanning the live ones.
            code = token.strip().upper()
            path = None
            for candidate in self._pairing_files():
                pairing = self._read_pairing_file(candidate)
                if pairing is not None and pairing.code == code:
                    path = candidate
                    break
            if path is None:
                raise IdentityError("invalid pairing token")
        pairing = self._read_pairing_file(path)
        if pairing is None:
            path.unlink(missing_ok=True)
            raise IdentityError("invalid pairing token")
        if time.time() >= pairing.expires_at:
            path.unlink(missing_ok=True)
            raise IdentityError("pairing token expired")
        # Atomically move the record out of the live folder: only one claim can win,
        # even if the CLI and server or two requests race.
        used_path = path.with_suffix(".used")
        try:
            os.replace(path, used_path)
        except FileNotFoundError as exc:
            raise IdentityError("pairing token already used") from exc
        used_path.unlink(missing_ok=True)
        return pairing

    def _sign_capability_token(self, record: DeviceRecord, *, now: float) -> str:
        issued_at = int(now)
        payload = {
            "v": 1,
            "owner": self._owner_id,
            "device": record.id,
            "name": record.name,
            "public_key_jwk": _canonical_public_jwk_copy(record.public_key_jwk),
            "capabilities": list(record.capabilities),
            "gen": record.generation,
            "iat": issued_at,
            "exp": issued_at + CAPABILITY_TOKEN_TTL,
        }
        encoded_payload = _b64url_encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signature = _sign_es256(self._owner_private_key, encoded_payload.encode("ascii"))
        return f"{encoded_payload}.{signature}"

    def claim_pairing(self, token: str, *, name: str, public_key_jwk: dict) -> dict:
        if not isinstance(name, str):
            raise IdentityError("device name must be a string")
        canonical_jwk, _ = _validate_public_jwk(public_key_jwk)
        pairing = self._consume_pairing(token)
        device_id = _hash_id("dev_", canonical_jwk)
        now = time.time()

        existing = self._devices.get(device_id)
        generation = (existing.generation if existing is not None else 0) + 1
        record = DeviceRecord(
            id=device_id,
            name=name,
            public_key_jwk=canonical_jwk,
            capabilities=list(pairing.capabilities),
            active=True,
            created_at=existing.created_at if existing is not None else now,
            generation=generation,
        )
        self._devices[device_id] = record
        self._save_devices()
        signed_token = self._sign_capability_token(record, now=now)
        return {
            "device_id": record.id,
            "capabilities": list(record.capabilities),
            "owner": self._owner_id,
            "token": signed_token,
        }

    # --- verification ----------------------------------------------------

    def verify_token(self, token: str | None) -> dict | None:
        if not isinstance(token, str) or token.count(".") != 1:
            return None
        encoded_payload, encoded_signature = token.split(".", 1)
        if not encoded_payload or not encoded_signature:
            return None
        try:
            payload_bytes = encoded_payload.encode("ascii")
            encoded_signature.encode("ascii")
        except UnicodeEncodeError:
            return None
        if not _verify_es256(
            self._owner_private_key.public_key(), payload_bytes, encoded_signature
        ):
            return None
        try:
            payload = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("v") != 1:
            return None
        if payload.get("owner") != self._owner_id:
            return None
        device_id = payload.get("device")
        if not isinstance(device_id, str):
            return None
        record = self._devices.get(device_id)
        if record is None or not record.active:
            return None
        if payload.get("gen", 0) != record.generation:
            return None
        if payload.get("public_key_jwk") != _canonical_public_jwk_copy(record.public_key_jwk):
            return None
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        if time.time() >= float(exp):
            return None
        capabilities = payload.get("capabilities")
        if not isinstance(capabilities, list):
            return None
        # The record is the authority: a token never outlives a capability change.
        return {
            **payload,
            "name": record.name,
            "capabilities": list(record.capabilities),
        }

    def verify_signature(self, device_id: str, message: bytes, signature_b64url: str) -> bool:
        try:
            if not isinstance(device_id, str):
                return False
            record = self._devices.get(device_id)
            if record is None or not record.active:
                return False
            if not isinstance(message, (bytes, bytearray)):
                return False
            if not isinstance(signature_b64url, str):
                return False
            _, public_key = _validate_public_jwk(record.public_key_jwk)
            return _verify_es256(public_key, bytes(message), signature_b64url)
        except Exception:
            return False

    # --- device management ----------------------------------------------

    def revoke(self, device_id: str) -> bool:
        if not isinstance(device_id, str):
            return False
        record = self._devices.get(device_id)
        if record is None:
            return False
        if record.active:
            record.active = False
            record.generation += 1
            self._save_devices()
        return True

    def devices(self) -> list[dict]:
        return [record.public_dict() for record in self._devices.values()]
