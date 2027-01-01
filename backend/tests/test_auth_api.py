"""Login, roles, refresh-token rotation, signed WMS requests and the audit log, through the
REST API with a real PostgreSQL (no MQTT broker needed)."""

import os
import time

import pytest

from fleet_schemas import signing

from .conftest import WMS, WMS_KEY_ID, WMS_SECRET, WmsAuth, bearer, token

pytestmark = [
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL (PostgreSQL)"),
    pytest.mark.anyio,
]
PASSWORDS = {"admin": "admin-password-123", "operator": "operator-password-1", "viewer": "viewer-password-12"}
CLIENT = {"X-Fleet-Client": "dashboard"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def c():
    import httpx
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from app import main
    from app.auth import api as auth_api
    from app.auth.users import bootstrap_users
    from app.config import get_settings
    from app.db import SessionLocal
    from app.fleet import Fleet
    from app.layout import get_layout
    from app.orders.engine import Dispatcher

    sync = create_engine(get_settings().database_url)
    with sync.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    sync.dispose()
    cfg = Config(os.path.join(os.path.dirname(__file__), "../alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "../alembic"))
    command.upgrade(cfg, "head")

    s = get_settings().model_copy(update={"fleet_admin_password": PASSWORDS["admin"],
                                          "fleet_operator_password": PASSWORDS["operator"],
                                          "fleet_viewer_password": PASSWORDS["viewer"]})
    async with SessionLocal() as db:
        assert await bootstrap_users(db, s) == ["admin", "operator", "viewer"]
        await db.commit()
    auth_api._throttle = None  # fresh login counters for every test
    main.fleet = Fleet(get_settings(), get_layout(), main.hub)
    main.dispatcher = Dispatcher(get_settings(), main.fleet, main.hub, publish=None)
    main.fleet.dispatcher = main.dispatcher
    from app.ops.monitor import Operations
    main.ops = Operations(get_settings(), main.fleet, main.hub, main.dispatcher, publish=None
                          )
    main.fleet.ops = main.dispatcher.ops = main.ops
    await main.fleet.seed_and_load()
    await main.ops.load()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        yield client


async def _login(c, user, password=None):
    return await c.post("/api/auth/login", json={"username": user, "password": password or PASSWORDS[user]})


# ------------------------------------------------------------------ roles
async def test_every_api_needs_a_token(c):
    for path in ("/api/robots", "/api/layout", "/api/events", "/api/orders", "/api/orders/stats",
                 "/api/setup/robots", "/api/setup/layouts", "/api/users", "/api/audit", "/api/auth/me",
                 "/api/fleet", "/api/alerts", "/api/robots/AMR-01/detail"):
        r = await c.get(path)
        assert r.status_code == 401, path
    assert (await c.get("/api/health")).status_code == 200  # health stays public (Docker checks it)


@pytest.mark.parametrize("role, method, path, body, want", [
    ("viewer", "GET", "/api/orders", None, 200),
    ("viewer", "POST", "/api/orders", {"location_code": "A-01-01"}, 403),
    ("viewer", "GET", "/api/setup/robots", None, 403),
    ("operator", "POST", "/api/orders", {"location_code": "A-01-01"}, 201),
    ("operator", "POST", "/api/orders/random?count=1", None, 201),
    ("operator", "POST", "/api/setup/layouts", {}, 403),
    ("operator", "POST", "/api/setup/robots/AMR-01/credentials", None, 403),
    ("operator", "GET", "/api/audit", None, 403),
    ("operator", "GET", "/api/users", None, 403),
    ("admin", "GET", "/api/setup/robots", None, 200),
    ("admin", "GET", "/api/users", None, 200),
    ("admin", "GET", "/api/audit/verify", None, 200),
    # operations (phase 6): everyone may look, stopping robots needs operator
    ("viewer", "GET", "/api/fleet", None, 200),
    ("viewer", "GET", "/api/alerts", None, 200),
    ("viewer", "GET", "/api/robots/AMR-01/detail", None, 200),
    ("viewer", "POST", "/api/fleet/pause", None, 403),
    ("viewer", "POST", "/api/fleet/resume", None, 403),
    ("viewer", "POST", "/api/robots/AMR-01/pause", None, 403),
    ("viewer", "POST", "/api/robots/AMR-01/maintenance", None, 403),
    ("viewer", "POST", "/api/robots/AMR-01/charge", None, 403),
    ("viewer", "POST", "/api/alerts/1/ack", None, 403),
    ("operator", "POST", "/api/robots/AMR-01/pause", None, 200),
    ("operator", "POST", "/api/robots/NOPE-9/pause", None, 404),
])
async def test_role_rules(c, role, method, path, body, want):
    r = await c.request(method, path, json=body, headers=bearer(role))
    assert r.status_code == want, r.text


# ------------------------------------------------------------------ login
async def test_login_gives_a_token_and_an_httponly_cookie(c):
    r = await _login(c, "operator")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["user"] == {"username": "operator", "role": "operator"} and body["expires_in"] == 900
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/auth" in cookie
    me = await c.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["role"] == "operator"


async def test_wrong_password_and_unknown_user_look_the_same(c):
    a = await _login(c, "operator", "wrong-password-1")
    b = await _login(c, "nobody", "wrong-password-1")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


async def test_five_wrong_passwords_lock_the_user_name(c):
    for _ in range(5):
        assert (await _login(c, "viewer", "a-wrong-password")).status_code == 401
    r = await _login(c, "viewer")  # even the right password, during the lock-out
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert (await _login(c, "operator")).status_code == 200  # other users are not locked


async def test_disabled_user_can_not_log_in_and_loses_open_sessions(c):
    r = await _login(c, "viewer")
    cookie = r.cookies["fleet_refresh"]
    patch = await c.patch("/api/users/viewer", json={"disabled": True}, headers=bearer("admin"))
    assert patch.status_code == 200 and patch.json()["disabled"] is True
    assert (await _login(c, "viewer")).status_code == 401
    c.cookies.set("fleet_refresh", cookie, path="/api/auth")
    assert (await c.post("/api/auth/refresh", headers=CLIENT)).status_code == 401


async def test_admin_can_not_lock_themselves_out(c):
    r = await c.patch("/api/users/admin", json={"role": "viewer"}, headers={"Authorization": f"Bearer {token('admin', 'admin')}"})
    assert r.status_code == 409


async def test_weak_passwords_are_refused(c):
    r = await c.post("/api/users", json={"username": "eve", "password": "short", "role": "viewer"}, headers=bearer("admin"))
    assert r.status_code == 400


# ------------------------------------------------------------------ refresh
async def test_refresh_rotates_and_a_reused_token_ends_the_login(c):
    from app.auth import users

    first = await _login(c, "operator")
    old = first.cookies["fleet_refresh"]
    assert (await c.post("/api/auth/refresh")).status_code == 403  # no X-Fleet-Client header
    r = await c.post("/api/auth/refresh", headers=CLIENT)
    assert r.status_code == 200 and r.json()["access_token"]
    new = r.cookies["fleet_refresh"]
    assert new != old

    # someone replays the old (already used) token after the grace period: the whole login ends
    users.REUSE_GRACE_S, grace = -1, users.REUSE_GRACE_S
    try:
        c.cookies.clear()
        c.cookies.set("fleet_refresh", old, path="/api/auth")
        assert (await c.post("/api/auth/refresh", headers=CLIENT)).status_code == 401
    finally:
        users.REUSE_GRACE_S = grace
    c.cookies.clear()
    c.cookies.set("fleet_refresh", new, path="/api/auth")
    assert (await c.post("/api/auth/refresh", headers=CLIENT)).status_code == 401  # the new one is dead too
    audit = (await c.get("/api/audit?action=auth.", headers=bearer("admin"))).json()
    assert any(a["action"] == "auth.refresh_reuse" for a in audit)


async def test_logout_ends_the_refresh_token(c):
    await _login(c, "viewer")
    assert (await c.post("/api/auth/logout", headers=CLIENT)).status_code == 204
    assert (await c.post("/api/auth/refresh", headers=CLIENT)).status_code == 401


# ------------------------------------------------------------------ signed WMS requests
async def test_wms_signature_rules(c):
    body = {"wms_order_id": "SIG-1", "location_code": "A-02-01"}
    assert (await c.post("/api/wms/orders", json=body)).status_code == 401
    assert (await c.post("/api/wms/orders", json=body, auth=WmsAuth(secret="wrong-secret-value"))).status_code == 401
    old = WmsAuth(timestamp=int(time.time()) - 400)
    r = await c.post("/api/wms/orders", json=body, auth=old)
    assert r.status_code == 401 and "timestamp_out_of_window" in r.text

    raw = b'{"wms_order_id":"SIG-1","location_code":"A-02-01"}'
    headers = {**signing.sign(WMS_KEY_ID, WMS_SECRET, "POST", "/api/wms/orders", raw), "Content-Type": "application/json"}
    tampered = raw.replace(b"A-02-01", b"A-01-01")
    r = await c.post("/api/wms/orders", content=tampered, headers=headers)
    assert r.status_code == 401 and "bad_signature" in r.text
    assert (await c.post("/api/wms/orders", content=raw, headers=headers)).status_code == 201
    replay = await c.post("/api/wms/orders", content=raw, headers=headers)
    assert replay.status_code == 401 and "replayed_nonce" in replay.text
    assert (await c.post("/api/wms/orders", json=body, auth=WMS)).status_code == 200  # new nonce: idempotent replay
    assert (await c.get("/api/wms/locations", auth=WMS)).status_code == 200
    big = b"x" * (70 * 1024)
    r = await c.post("/api/wms/orders", content=big, headers=signing.sign(WMS_KEY_ID, WMS_SECRET, "POST", "/api/wms/orders", big))
    assert r.status_code == 413

    audit = (await c.get("/api/audit?action=wms.", headers=bearer("admin"))).json()
    reasons = {a["detail"]["reason"] for a in audit}
    assert {"signature_missing", "bad_signature", "timestamp_out_of_window", "replayed_nonce"} <= reasons


# ------------------------------------------------------------------ audit log
async def test_audit_log_is_chained_and_append_only(c):
    from sqlalchemy import text

    from app.db import SessionLocal

    await _login(c, "admin")
    await _login(c, "admin", "wrong-password-x")
    await c.post("/api/orders", json={"location_code": "A-01-01"}, headers={"Authorization": f"Bearer {token('operator', 'olga')}"})
    log = (await c.get("/api/audit", headers=bearer("admin"))).json()
    by_action = {a["action"]: a for a in log}
    assert by_action["order.create"]["actor"] == "olga"  # the user from the token, not a fixed name
    assert by_action["auth.login_failed"]["detail"]["reason"] == "wrong_password"
    assert "wrong-password-x" not in str(log)  # a typed password is never logged
    v = (await c.get("/api/audit/verify", headers=bearer("admin"))).json()
    assert v["ok"] and v["rows"] >= 5

    for sql in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log"):
        async with SessionLocal() as db:
            with pytest.raises(Exception, match="append-only"):
                await db.execute(text(sql))
    # with the trigger switched off (what an attacker with full DB access could do), the chain shows it
    async with SessionLocal() as db:
        await db.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        await db.execute(text("UPDATE audit_log SET actor = 'nobody' WHERE action = 'order.create'"))
        await db.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))
        await db.commit()
    v = (await c.get("/api/audit/verify", headers=bearer("admin"))).json()
    assert v["ok"] is False and v["first_bad_id"] == by_action["order.create"]["id"]


async def test_demo_robots_have_their_own_hashed_passwords(c):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Robot
    from app.setup.mqtt_accounts import demo_password, verify_password

    async with SessionLocal() as db:
        robots = {r.id: r for r in (await db.execute(select(Robot))).scalars()}
    secret = os.environ["MQTT_DEMO_ROBOT_SECRET"]
    for rid in ("AMR-01", "AMR-02", "AMR-03"):
        assert robots[rid].mqtt_password_is_demo
        assert verify_password(demo_password(secret, rid), robots[rid].mqtt_password_hash)
    assert not verify_password(demo_password(secret, "AMR-02"), robots["AMR-01"].mqtt_password_hash)
    listed = (await c.get("/api/setup/robots", headers=bearer("admin"))).json()
    assert {r["id"]: r["credentials"] for r in listed}["AMR-01"] == "demo password"


# ------------------------------------------------------------------ live WebSocket
def test_websocket_needs_a_token_first():
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app import main
    from app.config import get_settings
    from app.fleet import Fleet
    from app.layout import get_layout

    main.fleet = Fleet(get_settings(), get_layout(), main.hub)
    tc = TestClient(main.app)  # no lifespan: nothing connects to MQTT
    with tc.websocket_connect("/ws/live") as ws:
        ws.send_json({"type": "hello"})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401
    with tc.websocket_connect("/ws/live") as ws:
        ws.send_json({"type": "auth", "token": "forged.token.value"})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401
    with pytest.raises(WebSocketDisconnect) as e, \
            tc.websocket_connect("/ws/live", headers={"origin": "https://evil.example"}) as ws:
        ws.receive_json()
    assert e.value.code == 4403
    with tc.websocket_connect("/ws/live", headers={"origin": "http://localhost:8080"}) as ws:
        ws.send_json({"type": "auth", "token": token("viewer", "vera")})
        first = ws.receive_json()
        assert first["type"] == "snapshot" and first["user"] == {"username": "vera", "role": "viewer"}
