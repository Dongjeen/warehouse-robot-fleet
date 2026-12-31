#!/usr/bin/env python3
"""Attack the running stack and check that every attempt is blocked. Used by CI; locally:

    docker compose up -d --build --wait
    python3 scripts/smoke-security.py

Each line names an attack and what stopped it. Standard library only (plus `docker compose exec`
for the MQTT clients that ship with the broker image).

  MQTT     plain 1883 closed, untrusted TLS refused, anonymous / wrong password refused,
           robot A can't log in as robot B, can't write B's telemetry or commands, can't read
           B's config
  HTTP     no token, wrong role, forged tokens (alg none, wrong key, edited claims, expired),
           password guessing, refresh-cookie rules
  WMS      unsigned, wrong key, edited body, old or future timestamp, replayed request,
           forged webhooks to the WMS
  audit    refusals are in the audit log, the hash chain checks out, and the database refuses
           UPDATE / DELETE on audit_log
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet  # noqa: E402  (scripts/fleet.py)

COMPOSE = ["docker", "compose"]
SITE = fleet.env("SITE_ID", "site01")
WMS_PAGE = "http://localhost:8090"
failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"   ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(what)


def section(name: str) -> None:
    print(f"\n== {name}")


# ------------------------------------------------------------------ helpers
def _load(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, fleet.ROOT / f"shared/fleet_schemas/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up here
    spec.loader.exec_module(mod)
    return mod


demo_password = _load("demo_credentials").demo_password
SECRET = fleet.env("MQTT_DEMO_ROBOT_SECRET")
PW = {rid: demo_password(SECRET, rid) for rid in ("AMR-01", "AMR-02")}
BACKEND_PW = fleet.env("MQTT_BACKEND_PASSWORD")
TLS = ["-h", "localhost", "-p", "8883", "--cafile", "/pki/ca.crt"]


def in_broker(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    """Run a shell snippet inside the mqtt container (it has mosquitto_pub / mosquitto_sub)."""
    return subprocess.run([*COMPOSE, "exec", "-T", "mqtt", "sh", "-c", script], capture_output=True, text=True,
                          timeout=timeout)


def q(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def pub(user: str | None, password: str | None, topic: str, msg: str, extra: str = "") -> subprocess.CompletedProcess:
    auth = f"-u {q(user)} -P {q(password)}" if user else ""
    return in_broker(f"mosquitto_pub {' '.join(TLS)} {extra} {auth} -t {q(topic)} -m {q(msg)}")


def topic(robot: str, kind: str) -> str:
    return f"wh/{SITE}/robots/{robot}/{kind}"


def watch_while(sub_user: str, sub_pw: str, sub_topic: str, action: str, seconds: int = 4) -> str:
    """Subscribe as one account, run `action` (shell, inside the broker container), return what arrived."""
    r = in_broker(f"""
        mosquitto_sub {' '.join(TLS)} -u {q(sub_user)} -P {q(sub_pw)} -t {q(sub_topic)} -W {seconds} -v > /tmp/seen.txt 2>/dev/null &
        sleep 1
        {action}
        wait
        cat /tmp/seen.txt""", timeout=seconds + 20)
    return r.stdout


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def make_jwt(claims: dict, key: str | None, alg: str = "HS256") -> str:
    head = b64url(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    body = b64url(json.dumps(claims).encode())
    if key is None:
        return f"{head}.{body}."
    sig = hmac.new(key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64url(sig)}"


def api(method: str, path: str, token: str | None = None, body: dict | None = None, headers: dict | None = None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    raw = None
    if body is not None:
        raw = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    return fleet.request(method, path, raw, h)


# ================================================================== MQTT
def test_mqtt() -> None:
    section("MQTT: transport and login")
    s = socket.socket()
    s.settimeout(2)
    closed = s.connect_ex(("127.0.0.1", 1883)) != 0
    s.close()
    check(closed, "plain MQTT on 1883 is closed (TLS only)")
    r = in_broker(f"mosquitto_pub -h localhost -p 8883 -u backend -P {q(BACKEND_PW)} -t x -m plain")
    check(r.returncode != 0, "a client that doesn't speak TLS can't connect to 8883", r.stderr)

    # a client that trusts only the public CAs (like a normal browser or OS) refuses our broker
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection(("127.0.0.1", 8883), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname="localhost"):
            refused = False
    except ssl.SSLCertVerificationError:
        refused = True
    check(refused, "the broker certificate is only trusted with our own CA")

    ca = in_broker("cat /pki/ca.crt").stdout
    with tempfile.NamedTemporaryFile("w", suffix=".crt", delete=False) as f:
        f.write(ca)
    ctx = ssl.create_default_context(cafile=f.name)
    try:
        with socket.create_connection(("127.0.0.1", 8883), timeout=5) as raw, \
                ctx.wrap_socket(raw, server_hostname="localhost") as tls:
            version = tls.version()
        good = version in ("TLSv1.2", "TLSv1.3")
    except (OSError, ssl.SSLError) as exc:
        good, version = False, str(exc)
    check(good, f"with our CA the TLS handshake works and the host name matches ({version})", version)
    r = in_broker(f"mosquitto_pub {' '.join(TLS)} -t {q(topic('AMR-01', 'telemetry'))} -m anon")
    check(r.returncode != 0, "anonymous client refused", r.stderr)
    r = pub("intruder", "guess", "test", "hi")
    check(r.returncode != 0, "unknown account refused", r.stderr)
    r = pub("AMR-01", PW["AMR-02"], topic("AMR-01", "telemetry"), "x")
    check(r.returncode != 0, "AMR-02's password does not log in as AMR-01 (each robot has its own)", r.stderr)
    r = pub("AMR-02", PW["AMR-02"], topic("AMR-02", "events"), "{}")
    check(r.returncode == 0, "AMR-02 with its own password logs in", r.stderr)

    section("MQTT: topic permissions (ACL)")
    fake = json.dumps({"seq": 999999999, "ts": "2027-01-01T00:00:00+00:00", "x": 1, "y": 1, "heading_deg": 0,
                       "speed_mps": 0, "battery_pct": 100, "status": "idle", "task_id": None, "spoofed": True})
    seen = watch_while("backend", BACKEND_PW, topic("AMR-01", "telemetry"),
                       f"mosquitto_pub {' '.join(TLS)} -u AMR-02 -P {q(PW['AMR-02'])} -t {q(topic('AMR-01', 'telemetry'))} -m {q(fake)}")
    check('"seq"' in seen and "spoofed" not in seen,
          "AMR-02 writing AMR-01's telemetry: dropped by the broker (real AMR-01 messages still arrive)", seen[:200])
    seen = watch_while("backend", BACKEND_PW, topic("AMR-01", "cmd"),
                       f"mosquitto_pub {' '.join(TLS)} -u AMR-02 -P {q(PW['AMR-02'])} -t {q(topic('AMR-01', 'cmd'))} -m SPOOFED_CMD")
    check("SPOOFED_CMD" not in seen, "AMR-02 sending a command to AMR-01: dropped (only the backend may write cmd)", seen[:200])
    seen = watch_while("backend", BACKEND_PW, topic("AMR-02", "cmd"),
                       f"mosquitto_pub {' '.join(TLS)} -u AMR-02 -P {q(PW['AMR-02'])} -t {q(topic('AMR-02', 'cmd'))} -m SELF_CMD")
    check("SELF_CMD" not in seen, "a robot can't write commands even to itself", seen[:200])
    own = in_broker(f"mosquitto_sub {' '.join(TLS)} -u AMR-01 -P {q(PW['AMR-01'])} -t {q(topic('AMR-01', 'config'))} -C 1 -W 4")
    other = in_broker(f"mosquitto_sub {' '.join(TLS)} -u AMR-02 -P {q(PW['AMR-02'])} -t {q(topic('AMR-01', 'config'))} -C 1 -W 4")
    check("config_id" in own.stdout and "config_id" not in other.stdout,
          "AMR-01 reads its own retained config, AMR-02 gets nothing when it tries", other.stdout[:120])
    wild = in_broker(f"mosquitto_sub {' '.join(TLS)} -u AMR-02 -P {q(PW['AMR-02'])} -t 'wh/#' -v -W 4")
    topics = {line.split(" ", 1)[0] for line in wild.stdout.splitlines() if line.strip()}
    others = sorted(t for t in topics if f"/robots/AMR-02/" not in t)
    check(not others, "AMR-02 subscribing to wh/# gets only its own topics, nothing of the other robots",
          ", ".join(others)[:160])

    status, _, raw = api("GET", "/api/robots/AMR-01", fleet.login("viewer"))
    pos = json.loads(raw) if status == 200 else {}
    check(status == 200 and not (pos.get("x") == 1 and pos.get("y") == 1 and pos.get("battery_pct") == 100),
          "the dashboard still shows AMR-01's real position", str(pos)[:120])


# ================================================================== HTTP
def test_http() -> None:
    section("dashboard API: login and roles")
    viewer, operator, admin = (fleet.login(u) for u in ("viewer", "operator", "admin"))
    for path in ("/api/robots", "/api/orders", "/api/events", "/api/setup/robots", "/api/audit"):
        status, headers, _ = api("GET", path)
        check(status == 401 and "bearer" in headers.get("www-authenticate", "").lower(), f"no token: GET {path} -> 401")

    order = {"location_code": "A-03-02"}
    rules = [
        ("viewer reads orders", viewer, "GET", "/api/orders", None, 200),
        ("viewer can't create an order", viewer, "POST", "/api/orders", order, 403),
        ("viewer can't open the setup API", viewer, "GET", "/api/setup/robots", None, 403),
        ("operator creates an order", operator, "POST", "/api/orders", order, 201),
        ("operator can't change the layout", operator, "POST", "/api/setup/layouts", {"from_published": True}, 403),
        ("operator can't register a robot", operator, "POST", "/api/setup/robots",
         {"id": "AMR-EVIL", "max_speed_mps": 1}, 403),
        ("operator can't read the audit log", operator, "GET", "/api/audit", None, 403),
        ("operator can't add users", operator, "POST", "/api/users",
         {"username": "mallory", "password": "x" * 16, "role": "admin"}, 403),
        ("admin opens the setup API", admin, "GET", "/api/setup/robots", None, 200),
        ("admin reads the audit log", admin, "GET", "/api/audit", None, 200),
    ]
    for what, token, method, path, body, want in rules:
        status, _, raw = api(method, path, token, body)
        check(status == want, f"{what}: {method} {path} -> {want}", f"got {status} {raw[:120]!r}")

    section("dashboard API: forged tokens")
    now = int(time.time())
    base = {"sub": "admin", "role": "admin", "iat": now, "exp": now + 600, "iss": "fleet-backend", "aud": "fleet-dashboard"}
    head, payload, sig = viewer.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    edited = b64url(json.dumps({**claims, "role": "admin"}).encode())
    forged = [
        ("alg none (no signature)", make_jwt(base, None, alg="none")),
        ("signed with a guessed key", make_jwt(base, "secret")),
        ("viewer token with role edited to admin", f"{head}.{edited}.{sig}"),
        ("correct key but expired", make_jwt({**base, "iat": now - 3600, "exp": now - 1800}, fleet.env("JWT_SECRET"))),
        ("correct key but another audience", make_jwt({**base, "aud": "someone-else"}, fleet.env("JWT_SECRET"))),
        ("garbage", "not.a.jwt"),
    ]
    for what, token in forged:
        status, _, _ = api("GET", "/api/setup/robots", token)
        check(status == 401, f"forged token, {what} -> 401", f"got {status}")

    section("dashboard API: password guessing and sessions")
    # a throw-away user, so the lock-out doesn't block the real accounts
    status, _, raw = api("POST", "/api/users", admin, {"username": "lockout-test", "password": "a-good-long-password",
                                                       "role": "viewer"})
    check(status in (201, 409), "admin creates a test user", f"{status} {raw[:100]!r}")
    codes = [api("POST", "/api/auth/login", body={"username": "lockout-test", "password": f"guess-{i}"})[0]
             for i in range(6)]
    check(codes[:5] == [401] * 5 and codes[5] == 429, "5 wrong passwords, then 429 (also for the right one)", str(codes))
    status, _, _ = api("POST", "/api/auth/login", body={"username": "lockout-test", "password": "a-good-long-password"})
    check(status == 429, "the right password is refused during the lock-out too", f"got {status}")
    t0 = time.perf_counter()
    status_unknown, _, raw_unknown = api("POST", "/api/auth/login", body={"username": "no-such-user", "password": "x" * 12})
    t_unknown = time.perf_counter() - t0
    t0 = time.perf_counter()
    status_wrong, _, raw_wrong = api("POST", "/api/auth/login", body={"username": "operator", "password": "x" * 12})
    t_wrong = time.perf_counter() - t0
    check(status_unknown == status_wrong == 401 and json.loads(raw_unknown) == json.loads(raw_wrong),
          "unknown user and wrong password get the same answer")
    check(t_unknown > 0.3 * t_wrong, f"... and take about as long ({t_unknown:.2f} s vs {t_wrong:.2f} s)")

    status, headers, raw = fleet.request("POST", "/api/auth/login",
                                         json.dumps({"username": "viewer", "password": fleet.env("FLEET_VIEWER_PASSWORD")}).encode(),
                                         {"Content-Type": "application/json"})
    cookie = headers.get("set-cookie", "")
    flags = cookie.lower()
    check(status == 200 and "httponly" in flags and "samesite=strict" in flags and "path=/api/auth" in flags,
          "refresh cookie is HttpOnly, SameSite=Strict, only sent to /api/auth", cookie[:160])
    token_cookie = cookie.split(";", 1)[0]
    status, _, _ = fleet.request("POST", "/api/auth/refresh", b"", {"Cookie": token_cookie})
    check(status == 403, "refresh without the X-Fleet-Client header (cross-site request) -> 403", f"got {status}")
    status, headers, _ = fleet.request("POST", "/api/auth/refresh", b"", {"Cookie": token_cookie, "X-Fleet-Client": "dashboard"})
    new_cookie = headers.get("set-cookie", "").split(";", 1)[0]
    check(status == 200 and new_cookie and new_cookie != token_cookie, "refresh works and gives a new refresh token")
    status, _, _ = fleet.request("POST", "/api/auth/logout", b"", {"Cookie": new_cookie, "X-Fleet-Client": "dashboard"})
    status2, _, _ = fleet.request("POST", "/api/auth/refresh", b"", {"Cookie": new_cookie, "X-Fleet-Client": "dashboard"})
    check(status == 204 and status2 == 401, "after logout the refresh token is dead", f"logout {status}, refresh {status2}")


# ================================================================== WMS
def test_wms() -> None:
    section("WMS API: signed requests")
    body = json.dumps({"wms_order_id": f"SEC-{int(time.time())}", "location_code": "A-02-01"})
    path = "/api/wms/orders"
    key_id, secret = fleet.env("WMS_HMAC_KEY_ID", "wms-1"), fleet.env("WMS_HMAC_SECRET")
    signing = fleet.signing
    json_h = {"Content-Type": "application/json"}

    def send(headers: dict, raw: str = body, method: str = "POST", p: str = path):
        return fleet.request(method, p, raw.encode(), {**json_h, **headers})

    def reason(raw: bytes) -> str:
        try:
            return json.loads(raw)["detail"]
        except (ValueError, KeyError):
            return raw[:80].decode(errors="replace")

    cases = [
        ("no signature", {}),
        ("old X-API-Key style header only", {"X-API-Key": secret}),
        ("signed with a wrong secret", signing.sign(key_id, "a-wrong-secret-value", "POST", path, body.encode())),
        ("unknown key id", signing.sign("wms-9", secret, "POST", path, body.encode())),
        ("timestamp 10 minutes old", signing.sign(key_id, secret, "POST", path, body.encode(), timestamp=int(time.time()) - 600)),
        ("timestamp 10 minutes in the future", signing.sign(key_id, secret, "POST", path, body.encode(), timestamp=int(time.time()) + 600)),
        ("signed for another path", signing.sign(key_id, secret, "POST", "/api/wms/locations", body.encode())),
        ("signed as GET, sent as POST", signing.sign(key_id, secret, "GET", path, body.encode())),
    ]
    for what, headers in cases:
        status, _, raw = send(headers)
        check(status == 401, f"{what} -> 401 ({reason(raw)})", f"got {status}")
    tampered = body.replace("A-02-01", "A-01-01")
    status, _, raw = send(signing.sign(key_id, secret, "POST", path, body.encode()), raw=tampered)
    check(status == 401, f"body changed after signing (other location) -> 401 ({reason(raw)})", f"got {status}")

    headers = signing.sign(key_id, secret, "POST", path, body.encode())
    first, _, raw1 = send(headers)
    again, _, raw2 = send(headers)
    check(first == 201, "correctly signed order -> 201", f"got {first} {raw1[:100]!r}")
    check(again == 401, f"the same signed request sent again (replay) -> 401 ({reason(raw2)})", f"got {again}")
    status, _, _ = fleet.wms("GET", "/api/wms/locations")
    check(status == 200, "signed GET works too")
    status, _, raw = fleet.request("POST", path, b"x" * (70 * 1024), {**json_h, **signing.sign(key_id, secret, "POST", path, b"x" * (70 * 1024))})
    check(status == 413, "body over 64 KB -> 413", f"got {status}")

    section("WMS webhook: forged status updates")
    status, _, raw = fleet.request("GET", "/orders", base=WMS_PAGE)
    before = json.loads(raw) if status == 200 else []
    fake = json.dumps({"event_id": 99999999, "wms_order_id": "FAKE-1", "status": "completed", "robot_id": "AMR-01"}).encode()
    for what, headers in [("unsigned", {}),
                          ("signed with a guessed secret", signing.sign("fleet", "a-wrong-secret-value", "POST", "/webhook", fake))]:
        status, _, _ = fleet.request("POST", "/webhook", fake, {**json_h, **headers}, base=WMS_PAGE)
        check(status == 401, f"fake webhook to the WMS, {what} -> 401", f"got {status}")
    status, _, raw = fleet.request("GET", "/orders", base=WMS_PAGE)
    after = json.loads(raw) if status == 200 else []
    check(not any(o["wms_order_id"] == "FAKE-1" for o in after) and len(after) >= len(before),
          "the WMS did not record the fake order")


# ================================================================== audit
def test_audit() -> None:
    section("audit log")
    admin = fleet.login("admin")
    status, _, raw = api("GET", "/api/audit?limit=500", admin)
    rows = json.loads(raw) if status == 200 else []
    actions = {r["action"] for r in rows}
    for action in ("auth.login", "auth.login_failed", "wms.signature_refused", "order.create", "user.create"):
        check(action in actions, f"audit log has {action}")
    refused = [r for r in rows if r["action"] == "wms.signature_refused"]
    check(any(r["detail"].get("reason") == "replayed_nonce" for r in refused), "... including the replayed WMS request")
    status, _, raw = api("GET", "/api/audit/verify", admin)
    v = json.loads(raw) if status == 200 else {}
    check(v.get("ok") is True and v.get("rows", 0) > 0, f"hash chain verifies ({v.get('rows')} rows)", str(v))
    db_user = fleet.env("POSTGRES_USER", "fleet")
    db_name = fleet.env("POSTGRES_DB", "fleet")
    for sql in ("UPDATE audit_log SET actor = 'nobody' WHERE id = 1", "DELETE FROM audit_log WHERE id = 1",
                "TRUNCATE audit_log"):
        r = subprocess.run([*COMPOSE, "exec", "-T", "db", "psql", "-U", db_user, "-d", db_name, "-v", "ON_ERROR_STOP=1",
                            "-c", sql], capture_output=True, text=True)
        check(r.returncode != 0 and "append-only" in r.stderr, f"database refuses: {sql.split(' ')[0]} on audit_log",
              r.stderr.strip()[:160])
    status, _, raw = api("GET", "/api/audit/verify", admin)
    check(status == 200 and json.loads(raw).get("ok") is True, "chain still verifies after the attempts")


def main() -> None:
    test_mqtt()
    test_http()
    test_wms()
    test_audit()
    print()
    if failures:
        print(f"security smoke test FAILED: {len(failures)} check(s)")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print("security smoke test passed: every attack above was blocked")


if __name__ == "__main__":
    main()
