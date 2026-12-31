import os

# API tests need PostgreSQL. CI starts one; locally:
#   docker run -d -p 127.0.0.1:5433:5432 -e POSTGRES_PASSWORD=fleet -e POSTGRES_USER=fleet postgres:16-alpine
#   TEST_DATABASE_URL=postgresql+psycopg://fleet:fleet@127.0.0.1:5433/fleet pytest
if os.getenv("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    os.environ["DB_NULL_POOL"] = "1"
    os.environ.setdefault("LAYOUT_FILE", os.path.join(os.path.dirname(__file__), "../../shared/layout/warehouse.json"))
    os.environ.setdefault("MQTT_ACCOUNTS_FILE", "/nonexistent/robots.passwd")

# The WMS key the order tests send (any value works, the server only compares).
os.environ.setdefault("WMS_API_KEY", "test-wms-key")
