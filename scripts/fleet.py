#!/usr/bin/env python3
"""Small client for the smoke tests and for trying the API by hand. Standard library only.

    python3 scripts/fleet.py login admin            prints an access token (password from .env)
    python3 scripts/fleet.py wms GET /api/wms/locations
    python3 scripts/fleet.py wms POST /api/wms/orders '{"wms_order_id": "T-1", "location_code": "A-03-02"}'
                                                    signed like the WMS signs, prints status, headers, body as JSON

    TOKEN=$(python3 scripts/fleet.py login operator)
    curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/orders

Reads .env from the current directory. API base: $API (default http://localhost:8000).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = os.getenv("API_BASE", "http://localhost:8000")


def _load_signing():
    # load shared/fleet_schemas/signing.py directly: its package needs pydantic, this file doesn't
    spec = importlib.util.spec_from_file_location("fleet_signing", ROOT / "shared/fleet_schemas/signing.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up here
    spec.loader.exec_module(mod)
    return mod


signing = _load_signing()


def env(name: str, default: str | None = None) -> str:
    if name in os.environ:
        return os.environ[name]
    path = Path(".env")
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip()
    if default is not None:
        return default
    raise SystemExit(f"{name} is not set (no .env in {Path.cwd()}?)")


def request(method: str, path: str, body: bytes | None = None, headers: dict | None = None,
            base: str = API) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(base + path, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def login(username: str, password: str | None = None) -> str:
    password = password or env(f"FLEET_{username.upper()}_PASSWORD")
    status, _, raw = request("POST", "/api/auth/login", json.dumps({"username": username, "password": password}).encode(),
                             {"Content-Type": "application/json"})
    if status != 200:
        raise SystemExit(f"login as {username} failed: HTTP {status} {raw[:200]!r}")
    return json.loads(raw)["access_token"]


def wms(method: str, path: str, body: str | bytes | None = None, **sign_kw) -> tuple[int, dict, bytes]:
    raw = body.encode() if isinstance(body, str) else (body or b"")
    headers = signing.sign(env("WMS_HMAC_KEY_ID", "wms-1"), env("WMS_HMAC_SECRET"), method, path, raw, **sign_kw)
    if raw:
        headers["Content-Type"] = "application/json"
    return request(method, path, raw or None, headers)


def main(argv: list[str]) -> None:
    if len(argv) >= 2 and argv[0] == "login":
        print(login(argv[1]))
    elif len(argv) >= 3 and argv[0] == "wms":
        status, headers, raw = wms(argv[1].upper(), argv[2], argv[3] if len(argv) > 3 else None)
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw.decode(errors="replace")
        print(json.dumps({"status": status, "headers": headers, "body": data}))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
