import os

import httpx

# API tests need PostgreSQL. CI starts one; locally:
#   docker run -d -p 127.0.0.1:5433:5432 -e POSTGRES_PASSWORD=fleet -e POSTGRES_USER=fleet postgres:16-alpine
#   TEST_DATABASE_URL=postgresql+psycopg://fleet:fleet@127.0.0.1:5433/fleet pytest
if os.getenv("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    os.environ["DB_NULL_POOL"] = "1"
    os.environ.setdefault("LAYOUT_FILE", os.path.join(os.path.dirname(__file__), "../../shared/layout/warehouse.json"))
    os.environ.setdefault("MQTT_ACCOUNTS_FILE", "/nonexistent/robots.passwd")

# Test-only secrets (any values work; production values come from .env).
JWT_SECRET = "test-jwt-secret-0123456789abcdef0123456789"
WMS_KEY_ID, WMS_SECRET = "wms-test", "test-wms-hmac-secret"
WEBHOOK_SECRET = "test-webhook-secret"
os.environ.setdefault("JWT_SECRET", JWT_SECRET)
os.environ.setdefault("WMS_HMAC_KEYS", f"{WMS_KEY_ID}:{WMS_SECRET}")
os.environ.setdefault("WMS_WEBHOOK_SECRET", WEBHOOK_SECRET)
os.environ.setdefault("MQTT_DEMO_ROBOT_SECRET", "test-demo-robot-secret")
os.environ.setdefault("PASSWORD_ITERATIONS", "1000")  # fast tests; production uses 600 000


def token(role: str, username: str | None = None, ttl_s: int = 900) -> str:
    """A valid access token for `role` without logging in (tokens are stateless)."""
    from app.auth.tokens import issue_access
    return issue_access(JWT_SECRET, username or f"test-{role}", role, None, ttl_s)[0]


def bearer(role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(role)}"}


class WmsAuth(httpx.Auth):
    """Signs a request the way the WMS does (see fleet_schemas/signing.py)."""

    requires_request_body = True

    def __init__(self, key_id: str = WMS_KEY_ID, secret: str = WMS_SECRET, **sign_kw) -> None:
        self.key_id, self.secret, self.sign_kw = key_id, secret, sign_kw

    def auth_flow(self, request):
        from fleet_schemas import signing
        path = request.url.raw_path.decode()
        request.headers.update(signing.sign(self.key_id, self.secret, request.method, path, request.content, **self.sign_kw))
        yield request


WMS = WmsAuth()
os.environ.setdefault("MQTT_DEMO_PLC_SECRET", "test-demo-plc-secret")
os.environ.setdefault("LINES_FILE", os.path.join(os.path.dirname(__file__), "../../shared/layout/lines.json"))
