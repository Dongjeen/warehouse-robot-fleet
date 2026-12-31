"""HMAC-SHA256 request signing between the fleet backend and the WMS (both directions).

Why not just an API key? A key in a header travels with every request: anyone who sees one
request (a log line, a proxy, a debugging session) can send their own orders forever. With a
signature the secret never leaves either side, and each request proves three things:

    who      the key id names a shared secret only the two systems know
    what     the signature covers the method, the path and a SHA-256 of the exact body bytes,
             so changing one byte of the order makes it invalid
    when     a timestamp (rejected if more than 5 minutes off) and a random nonce that the
             receiver remembers for that window, so a captured request can't be sent again

Headers on every signed request:

    X-Signature-Key-Id:    wms-1                    which secret (lets you rotate keys)
    X-Signature-Timestamp: 1767225600               unix seconds
    X-Signature-Nonce:     3f9c...                  16+ random bytes, hex
    X-Signature:           v1=<hex HMAC-SHA256 of the canonical string below>

    canonical string = "v1\\n{timestamp}\\n{nonce}\\n{METHOD}\\n{path?query}\\n{sha256(body) hex}"

Standard library only, so the scripts in scripts/ can load this file without installing anything.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass

VERSION = "v1"
MAX_SKEW_S = 300  # a request more than 5 minutes old (or in the future) is refused
NONCE_RE = re.compile(r"^[0-9a-f]{32,64}$")
KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

H_KEY_ID = "X-Signature-Key-Id"
H_TIMESTAMP = "X-Signature-Timestamp"
H_NONCE = "X-Signature-Nonce"
H_SIGNATURE = "X-Signature"


class SignatureError(Exception):
    """`reason` is a short code that is safe to return to the caller and to log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Verified:
    key_id: str
    timestamp: int
    nonce: str


def canonical(timestamp: int, nonce: str, method: str, path: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return f"{VERSION}\n{timestamp}\n{nonce}\n{method.upper()}\n{path}\n{digest}".encode()


def signature(secret: str, timestamp: int, nonce: str, method: str, path: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), canonical(timestamp, nonce, method, path, body), hashlib.sha256)
    return f"{VERSION}={mac.hexdigest()}"


def sign(key_id: str, secret: str, method: str, path: str, body: bytes = b"", *,
         timestamp: int | None = None, nonce: str | None = None) -> dict[str, str]:
    """Headers to add to a request. `path` is the URL path plus `?query` if there is one."""
    ts = int(time.time()) if timestamp is None else timestamp
    nonce = nonce or secrets.token_hex(16)
    return {
        H_KEY_ID: key_id,
        H_TIMESTAMP: str(ts),
        H_NONCE: nonce,
        H_SIGNATURE: signature(secret, ts, nonce, method, path, body),
    }


def parse_keys(spec: str) -> dict[str, str]:
    """'id1:secret1,id2:secret2' -> {id: secret}. Two keys at once let you rotate without downtime:
    add the new one on the receiver, switch the sender, then remove the old one."""
    keys: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        key_id, sep, secret = part.partition(":")
        if not sep or not KEY_ID_RE.match(key_id) or len(secret) < 16:
            raise ValueError("each key must be 'id:secret' with a secret of at least 16 characters")
        keys[key_id] = secret
    return keys


def verify(keys: Mapping[str, str], headers: Mapping[str, str], method: str, path: str, body: bytes,
           *, now: float | None = None, max_skew_s: int = MAX_SKEW_S) -> Verified:
    """Check a signed request. Raises SignatureError. The caller must still check the nonce
    has not been seen before (see `Verified.nonce`): only it knows where nonces are kept."""
    get = {k.lower(): v for k, v in headers.items()}.get
    key_id, ts_raw, nonce, sig = (get(h.lower()) for h in (H_KEY_ID, H_TIMESTAMP, H_NONCE, H_SIGNATURE))
    if not (key_id and ts_raw and nonce and sig):
        raise SignatureError("signature_missing")
    secret = keys.get(key_id)
    if secret is None:
        raise SignatureError("unknown_key_id")
    if not ts_raw.isdigit() or len(ts_raw) > 12:
        raise SignatureError("bad_timestamp")
    ts = int(ts_raw)
    if abs((time.time() if now is None else now) - ts) > max_skew_s:
        raise SignatureError("timestamp_out_of_window")
    if not NONCE_RE.match(nonce):
        raise SignatureError("bad_nonce")
    expected = signature(secret, ts, nonce, method, path, body)
    # compare_digest takes the same time whether the first or the last character differs,
    # so an attacker can't find the right signature one character at a time by timing.
    if not hmac.compare_digest(expected.encode(), sig.strip().encode()):
        raise SignatureError("bad_signature")
    return Verified(key_id=key_id, timestamp=ts, nonce=nonce)
