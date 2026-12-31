"""Security building blocks without a database: request signatures, passwords, tokens,
login throttle, demo robot passwords, the audit hash."""

import base64
import json
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from fleet_schemas import signing
from fleet_schemas.demo_credentials import demo_password

from .conftest import JWT_SECRET

KEYS = {"wms-1": "a-shared-secret-value", "wms-2": "the-next-secret-value"}
BODY = b'{"wms_order_id":"W-1","location_code":"A-01-01"}'
PATH = "/api/wms/orders"


# ------------------------------------------------------------------ signatures
def _signed(**kw):
    return signing.sign("wms-1", KEYS["wms-1"], "POST", PATH, BODY, **kw)


def test_a_signed_request_verifies():
    v = signing.verify(KEYS, _signed(), "POST", PATH, BODY)
    assert v.key_id == "wms-1" and len(v.nonce) == 32


def test_either_key_works_during_rotation():
    h = signing.sign("wms-2", KEYS["wms-2"], "POST", PATH, BODY)
    assert signing.verify(KEYS, h, "POST", PATH, BODY).key_id == "wms-2"


@pytest.mark.parametrize("change, reason", [
    (lambda h, b, p, m: ({}, b, p, m), "signature_missing"),
    (lambda h, b, p, m: (h, b.replace(b"A-01-01", b"A-01-02"), p, m), "bad_signature"),
    (lambda h, b, p, m: (h, b, "/api/wms/locations", m), "bad_signature"),
    (lambda h, b, p, m: (h, b, p, "PUT"), "bad_signature"),
    (lambda h, b, p, m: ({**h, signing.H_KEY_ID: "wms-9"}, b, p, m), "unknown_key_id"),
    (lambda h, b, p, m: ({**h, signing.H_TIMESTAMP: "12abc"}, b, p, m), "bad_timestamp"),
    (lambda h, b, p, m: ({**h, signing.H_NONCE: "short"}, b, p, m), "bad_nonce"),
    (lambda h, b, p, m: ({**h, signing.H_SIGNATURE: "v1=" + "0" * 64}, b, p, m), "bad_signature"),
])
def test_any_change_breaks_the_signature(change, reason):
    headers, body, path, method = change(_signed(), BODY, PATH, "POST")
    with pytest.raises(signing.SignatureError) as e:
        signing.verify(KEYS, headers, method, path, body)
    assert e.value.reason == reason


def test_old_and_future_timestamps_are_refused():
    now = time.time()
    for ts in (int(now) - 301, int(now) + 301):
        with pytest.raises(signing.SignatureError) as e:
            signing.verify(KEYS, _signed(timestamp=ts), "POST", PATH, BODY, now=now)
        assert e.value.reason == "timestamp_out_of_window"
    assert signing.verify(KEYS, _signed(timestamp=int(now) - 299), "POST", PATH, BODY, now=now)


def test_header_names_are_case_insensitive():
    lower = {k.lower(): v for k, v in _signed().items()}
    assert signing.verify(KEYS, lower, "POST", PATH, BODY)


def test_key_spec_parsing():
    assert signing.parse_keys("a:0123456789abcdef, b:fedcba9876543210") == {"a": "0123456789abcdef",
                                                                           "b": "fedcba9876543210"}
    for bad in ("no-secret", "a:short", "bad id:0123456789abcdef"):
        with pytest.raises(ValueError):
            signing.parse_keys(bad)


# ------------------------------------------------------------------ passwords
def test_password_hash_round_trip_and_upgrade():
    from app.auth import passwords
    h = passwords.hash_password("correct horse battery", 1000)
    assert h.startswith("pbkdf2_sha256$1000$") and "correct" not in h
    assert passwords.verify_password("correct horse battery", h)
    assert not passwords.verify_password("correct horse batterY", h)
    assert passwords.hash_password("same", 1000) != passwords.hash_password("same", 1000)  # random salt
    assert passwords.needs_rehash(h, 600_000) and not passwords.needs_rehash(h, 1000)
    assert not passwords.verify_password("x", "garbage")
    assert passwords.check_strength("short") and passwords.check_strength("long enough pass") is None


# ------------------------------------------------------------------ tokens
def _b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


def test_access_token_round_trip():
    from app.auth.tokens import decode_access, issue_access
    token, exp = issue_access(JWT_SECRET, "alice", "operator", "fam1", 900)
    p = decode_access(JWT_SECRET, token)
    assert (p.username, p.role, p.session) == ("alice", "operator", "fam1")
    assert abs((p.expires_at - exp).total_seconds()) < 1


def test_forged_tokens_are_refused():
    from app.auth.tokens import decode_access, issue_access
    good, _ = issue_access(JWT_SECRET, "bob", "viewer", None, 900)
    head, payload, sig = good.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    now = int(time.time())
    forged = {
        "alg none": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64({**claims, 'role': 'admin'})}.",
        "edited role": f"{head}.{_b64({**claims, 'role': 'admin'})}.{sig}",
        "other key": jwt.encode({**claims, "role": "admin"}, "guessed-key-guessed-key-guessed-key", algorithm="HS256"),
        "expired": jwt.encode({**claims, "iat": now - 7200, "exp": now - 3600}, JWT_SECRET, algorithm="HS256"),
        "wrong audience": jwt.encode({**claims, "aud": "other"}, JWT_SECRET, algorithm="HS256"),
        "no exp": jwt.encode({k: v for k, v in claims.items() if k != "exp"}, JWT_SECRET, algorithm="HS256"),
        "HS512": jwt.encode(claims, JWT_SECRET, algorithm="HS512"),
    }
    for name, token in forged.items():
        with pytest.raises(jwt.InvalidTokenError):
            decode_access(JWT_SECRET, token)
            pytest.fail(f"accepted a forged token: {name}")


# ------------------------------------------------------------------ throttle
def test_login_throttle_locks_a_user_name_for_the_window():
    from app.auth.throttle import LoginThrottle
    now = [1000.0]
    t = LoginThrottle(max_failures=3, window_s=60, clock=lambda: now[0], client_max_failures=5)
    for _ in range(3):
        assert t.retry_after("user:a", "client:1") == 0
        t.failed("user:a", "client:1")
    assert t.retry_after("user:a", "client:1") > 0
    assert t.retry_after("user:b", "client:2") == 0  # other user, other client: not affected
    now[0] += 61
    assert t.retry_after("user:a", "client:1") == 0  # window passed


def test_login_throttle_per_client_limit():
    from app.auth.throttle import LoginThrottle
    t = LoginThrottle(max_failures=3, window_s=60, client_max_failures=5)
    for i in range(5):
        t.failed(f"user:u{i}", "client:9")  # one guess each at five different names
    assert t.retry_after("user:fresh", "client:9") > 0


# ------------------------------------------------------------------ robots and audit
def test_demo_robots_get_different_passwords():
    pws = {rid: demo_password("one-secret", rid) for rid in ("AMR-01", "AMR-02", "AMR-03")}
    assert len(set(pws.values())) == 3 and all(len(p) == 32 for p in pws.values())
    assert demo_password("one-secret", "AMR-01") == pws["AMR-01"]  # the simulator derives the same
    assert demo_password("another-secret", "AMR-01") != pws["AMR-01"]


def test_audit_hash_covers_every_field():
    from app.audit import GENESIS, row_hash
    t = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)
    base = row_hash(GENESIS, "alice", "layout.publish", "layout:2", {"version": 2}, t)
    assert base == row_hash(GENESIS, "alice", "layout.publish", "layout:2", {"version": 2},
                            t.astimezone(timezone(timedelta(hours=9))))  # same moment, other time zone
    variants = [
        ("0" * 63 + "1", "alice", "layout.publish", "layout:2", {"version": 2}, t),
        (GENESIS, "mallory", "layout.publish", "layout:2", {"version": 2}, t),
        (GENESIS, "alice", "layout.delete", "layout:2", {"version": 2}, t),
        (GENESIS, "alice", "layout.publish", "layout:3", {"version": 2}, t),
        (GENESIS, "alice", "layout.publish", "layout:2", {"version": 3}, t),
        (GENESIS, "alice", "layout.publish", "layout:2", {"version": 2}, t + timedelta(microseconds=1)),
    ]
    assert all(row_hash(*v) != base for v in variants)
