"""Per-robot MQTT passwords, written in Mosquitto's own password-file format.

The backend never keeps a plain password: it shows it once, stores only the PBKDF2 hash
and writes `robots.passwd` to a volume shared with the broker. The broker's entrypoint
merges it into its password file and reloads (SIGHUP) when it changes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import tempfile

from fleet_schemas.demo_credentials import demo_password  # noqa: F401  (re-exported)

ITERATIONS = 20_000  # same default as mosquitto_passwd 2.x ($7$ = PBKDF2-SHA512)
SALT_BYTES = 64


def new_password() -> str:
    return secrets.token_urlsafe(18)  # 24 characters, ~144 bits


def hash_password(password: str, *, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or os.urandom(SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, iterations, 64)
    return f"$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        _, kind, iterations, salt_b64, hash_b64 = encoded.split("$")
    except ValueError:
        return False
    if kind != "7":
        return False
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), base64.b64decode(salt_b64), int(iterations), 64)
    return hmac.compare_digest(dk, base64.b64decode(hash_b64))


def render_password_file(entries: dict[str, str]) -> str:
    """username -> hash, one `user:hash` line each, sorted so the file is stable."""
    for user in entries:
        if ":" in user or "\n" in user:
            raise ValueError("bad username")
    return "".join(f"{u}:{h}\n" for u, h in sorted(entries.items()))


def write_password_file(path: str, entries: dict[str, str]) -> bool:
    """Atomically replace the file. Returns False when the directory isn't there
    (e.g. running tests without the shared volume)."""
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        return False
    content = render_password_file(entries)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".robots.passwd.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True
