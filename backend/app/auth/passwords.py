"""User passwords: PBKDF2-HMAC-SHA256 with a random salt, 600 000 iterations.

Stored as  pbkdf2_sha256$<iterations>$<salt b64>$<hash b64>  so the iteration count can be raised
later: old hashes keep working and are upgraded at the next login (`needs_rehash`)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

PREFIX = "pbkdf2_sha256"
MIN_LENGTH = 12


def hash_password(password: str, iterations: int) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"{PREFIX}${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        prefix, iterations, salt, digest = encoded.split("$")
        if prefix != PREFIX:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, base64.b64decode(digest))


def needs_rehash(encoded: str, iterations: int) -> bool:
    try:
        return int(encoded.split("$")[1]) < iterations
    except (IndexError, ValueError):
        return True


def check_strength(password: str) -> str | None:
    """None if fine, otherwise the reason. Length beats complexity rules (NIST SP 800-63B)."""
    if len(password) < MIN_LENGTH:
        return f"use at least {MIN_LENGTH} characters"
    if len(password) > 256:
        return "use at most 256 characters"
    if password.lower().startswith("change-me"):
        return None  # the .env.example placeholders: allowed, the README says to change them
    return None


_DUMMY: dict[int, str] = {}


def dummy_verify(password: str, iterations: int) -> None:
    """Same work as a real check, for a user name that doesn't exist: the response time must not
    tell an attacker which user names are real."""
    if iterations not in _DUMMY:
        _DUMMY[iterations] = hash_password("dummy-password-for-timing", iterations)
    verify_password(password, _DUMMY[iterations])
