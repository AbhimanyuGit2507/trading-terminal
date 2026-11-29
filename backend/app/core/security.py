"""Single-user authentication, brute-force backoff, and DB secret-at-rest protection."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from collections import defaultdict

from app.core.config import get_settings

_ENC_PREFIX = "enc:v2:"


def is_auth_required() -> bool:
    """Return True when TERMINAL_ACCESS_KEY is configured."""
    return bool(get_settings().terminal_access_key.strip())


def verify_terminal_key(candidate: str | None) -> bool:
    """Constant-time comparison of the user-provided terminal passcode."""
    expected = get_settings().terminal_access_key.strip()
    if not expected:
        return True
    if not candidate:
        return False
    return hmac.compare_digest(candidate.strip().encode("utf-8"), expected.encode("utf-8"))


def _derive_key_bytes() -> bytes | None:
    settings = get_settings()
    raw = settings.credential_encryption_key.strip() or settings.terminal_access_key.strip()
    if not raw:
        return None
    return hashlib.sha256(f"tradefastly-cred-v2:{raw}".encode()).digest()


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    while sum(len(b) for b in blocks) < length:
        blocks.append(
            hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        )
        counter += 1
    return b"".join(blocks)[:length]


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a sensitive token for DB storage using authenticated HMAC-CTR."""
    if not plaintext or plaintext.startswith(_ENC_PREFIX):
        return plaintext
    master = _derive_key_bytes()
    if master is None:
        return plaintext

    enc_key = hashlib.sha256(b"enc:" + master).digest()
    mac_key = hashlib.sha256(b"mac:" + master).digest()
    nonce = os.urandom(16)
    pt_bytes = plaintext.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(pt_bytes))
    ct_bytes = bytes(a ^ b for a, b in zip(pt_bytes, stream, strict=True))
    tag = hmac.new(mac_key, nonce + ct_bytes, hashlib.sha256).digest()
    return (
        f"{_ENC_PREFIX}"
        f"{base64.urlsafe_b64encode(nonce).decode()}:"
        f"{base64.urlsafe_b64encode(tag).decode()}:"
        f"{base64.urlsafe_b64encode(ct_bytes).decode()}"
    )


def decrypt_secret(stored: str) -> str:
    """Decrypt an encrypted token from DB storage; passes through plaintext dev rows."""
    if not stored or not stored.startswith(_ENC_PREFIX):
        return stored
    master = _derive_key_bytes()
    if master is None:
        return ""

    try:
        payload = stored[len(_ENC_PREFIX) :]
        nonce_b64, tag_b64, ct_b64 = payload.split(":", 2)
        nonce = base64.urlsafe_b64decode(nonce_b64.encode())
        tag = base64.urlsafe_b64decode(tag_b64.encode())
        ct_bytes = base64.urlsafe_b64decode(ct_b64.encode())
    except (ValueError, TypeError):
        return ""

    enc_key = hashlib.sha256(b"enc:" + master).digest()
    mac_key = hashlib.sha256(b"mac:" + master).digest()
    expected_tag = hmac.new(mac_key, nonce + ct_bytes, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        return ""
    stream = _keystream(enc_key, nonce, len(ct_bytes))
    pt_bytes = bytes(a ^ b for a, b in zip(ct_bytes, stream, strict=True))
    return pt_bytes.decode("utf-8", errors="ignore")


class AuthRateLimiter:
    """In-memory brute-force protection for /api/v1/system/auth-verify."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 60) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures.get(key, []) if ts >= cutoff]
        self._failures[key] = recent
        return recent

    def is_blocked(self, client_id: str) -> bool:
        now = time.monotonic()
        return len(self._prune(client_id, now)) >= self.max_failures

    def record_failure(self, client_id: str) -> None:
        now = time.monotonic()
        recent = self._prune(client_id, now)
        recent.append(now)
        self._failures[client_id] = recent

    def reset(self, client_id: str) -> None:
        self._failures.pop(client_id, None)


auth_rate_limiter = AuthRateLimiter()

