"""End-to-end through the REST API with a real PostgreSQL (no MQTT broker needed)."""

import os
import struct
import zlib

import pytest

from .conftest import bearer

pytestmark = [
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL (PostgreSQL)"),
    pytest.mark.anyio,
]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    import httpx
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from app import main
    from app.config import get_settings
    from app.fleet import Fleet
    from app.layout import get_layout

    # fresh schema for every test
    sync = create_engine(get_settings().database_url)
    with sync.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    sync.dispose()
    cfg = Config(os.path.join(os.path.dirname(__file__), "../alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "../alembic"))
    command.upgrade(cfg, "head")

    main.fleet = Fleet(get_settings(), get_layout(), main.hub)
    await main.fleet.seed_and_load()  # imports the demo warehouse as published v1
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=bearer("admin")) as c:
        yield c


async def test_first_start_publishes_the_demo_warehouse(client):
    layout = (await client.get("/api/layout")).json()
    assert layout["version"] == 1 and len(layout["zones"]) == 8
    robots = (await client.get("/api/setup/robots")).json()
    assert [r["id"] for r in robots] == ["AMR-01", "AMR-02", "AMR-03"]
    assert all(r["config"]["state"] == "pending" for r in robots)  # no robot has answered yet
    check = (await client.post("/api/setup/layouts/1/validate")).json()
    assert check["ok"]


async def test_draft_edit_validate_publish(client):
    draft = (await client.post("/api/setup/layouts", json={"from_published": True})).json()
    did = draft["id"]
    assert draft["status"] == "draft" and draft["based_on_version"] == 1
    assert draft["slots"] == {"total": 132, "mapped": 132}  # codes were copied

    # published versions are read-only
    assert (await client.post("/api/setup/layouts/1/zones", json={"type": "charger", "rect": [1, 1, 1, 1]})).status_code == 409
    # only one draft at a time
    assert (await client.post("/api/setup/layouts", json={})).status_code == 409

    rack = (await client.post(f"/api/setup/layouts/{did}/zones",
                              json={"type": "rack", "rect": [8, 21, 10, 1.2], "levels": 2})).json()
    assert rack["key"] == "R-1" and rack["bays"] == 5 and rack["code_prefix"] == "E"
    check = (await client.post(f"/api/setup/layouts/{did}/validate")).json()
    assert not check["ok"]
    assert (await client.post(f"/api/setup/layouts/{did}/publish")).status_code == 422

    filled = (await client.post(f"/api/setup/layouts/{did}/locations/autofill")).json()
    assert filled["filled"] == 10
    # moving the rack keeps its codes
    moved = (await client.patch(f"/api/setup/zones/{rack['id']}", json={"rect": [9, 21, 10, 1.2]})).json()
    assert moved["codes_dropped"] == 0
    # fewer bays drops the codes of the removed bay
    fewer = (await client.patch(f"/api/setup/zones/{rack['id']}", json={"bays": 4})).json()
    assert fewer["codes_dropped"] == 2

    assert (await client.post(f"/api/setup/layouts/{did}/validate")).json()["ok"]
    pub = (await client.post(f"/api/setup/layouts/{did}/publish")).json()
    assert pub["version"] == 2
    layouts = {l["id"]: l["status"] for l in (await client.get("/api/setup/layouts")).json()}
    assert layouts == {1: "archived", did: "published"}
    assert (await client.get("/api/layout")).json()["version"] == 2
    audit = (await client.get("/api/setup/audit")).json()
    assert audit[0]["action"] == "layout.publish" and audit[0]["detail"]["version"] == 2


async def test_no_go_polygon_over_a_rack_fails_validation(client):
    did = (await client.post("/api/setup/layouts", json={})).json()["id"]
    ng = await client.post(f"/api/setup/layouts/{did}/zones",
                           json={"type": "no_go", "points": [[10, 3], [12, 3], [11, 6]]})
    assert ng.status_code == 201
    check = (await client.post(f"/api/setup/layouts/{did}/validate")).json()
    overlaps = next(c for c in check["checks"] if c["id"] == "overlaps")
    assert not overlaps["ok"] and overlaps["items"] == ["R-A overlaps NG-1"]
    assert (await client.post(f"/api/setup/layouts/{did}/zones",
                              json={"type": "rack", "points": [[1, 1], [2, 1], [2, 2]]})).status_code == 422


async def test_csv_import(client):
    did = (await client.post("/api/setup/layouts", json={})).json()["id"]
    csv = "location_code,rack,bay,level\nZ-01-01,R-A,1,1\nZ-01-01,R-A,1,2\nB-01-01,Rack A,1,2\nZ-02-01,R-X,2,1\n"
    r = (await client.post(f"/api/setup/layouts/{did}/locations/import", content=csv,
                           headers={"content-type": "text/csv"})).json()
    # line 3 duplicates a code, line 4 uses a code rack B already has, line 5 names no rack
    assert r["applied"] == 1 and r["error_count"] == 3
    slots = (await client.get(f"/api/setup/layouts/{did}/slots")).json()
    assert next(s for s in slots if s["rack_key"] == "R-A" and s["bay"] == 1 and s["level"] == 1)["code"] == "Z-01-01"
    assert (await client.get(f"/api/setup/layouts/{did}/locations.csv")).text.startswith("location_code,rack,bay,level")


async def test_floor_plan_upload_and_scale(client):
    did = (await client.post("/api/setup/layouts", json={"from_published": False, "name": "Blank"})).json()["id"]
    bad = await client.put(f"/api/setup/layouts/{did}/map-image", content=b"<svg onload=alert(1)>")
    assert bad.status_code == 415

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1000, 600, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")
    up = (await client.put(f"/api/setup/layouts/{did}/map-image", content=png)).json()
    assert up["map_image"]["width_px"] == 1000 and up["meters_per_px"] is None
    scaled = (await client.post(f"/api/setup/layouts/{did}/scale",
                                json={"p1": [100, 100], "p2": [500, 100], "distance_m": 20})).json()
    assert scaled["meters_per_px"] == pytest.approx(0.05)
    assert (scaled["width_m"], scaled["height_m"]) == (50.0, 30.0)
    img = await client.get(up["map_image"]["url"])
    assert img.headers["content-type"] == "image/png" and img.headers["x-content-type-options"] == "nosniff"


async def test_robot_registration_shows_the_password_once(client):
    bad = await client.post("/api/setup/robots", json={"id": "AMR 9", "max_speed_mps": 1})
    assert bad.status_code == 400
    r = (await client.post("/api/setup/robots", json={"id": "AMR-04", "max_speed_mps": 1.1,
                                                      "home_charger_key": "CHG"})).json()
    pw = r["credentials"]["password"]
    assert len(pw) >= 20 and pw in r["credentials"]["simulator_command"]
    listed = (await client.get("/api/setup/robots")).json()
    amr4 = next(x for x in listed if x["id"] == "AMR-04")
    assert amr4["credentials"] == "own password" and pw not in str(listed)
    assert amr4["config"]["expected_layout_version"] == 1

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Robot
    from app.setup.mqtt_accounts import verify_password
    async with SessionLocal() as db:
        stored = (await db.execute(select(Robot.mqtt_password_hash).where(Robot.id == "AMR-04"))).scalar_one()
    assert stored.startswith("$7$") and verify_password(pw, stored) and pw not in stored

    again = (await client.post("/api/setup/robots/AMR-04/credentials")).json()["credentials"]["password"]
    assert again != pw
    assert (await client.patch("/api/setup/robots/AMR-04", json={"battery_return_pct": 40})).status_code == 400
    assert (await client.delete("/api/setup/robots/AMR-04")).status_code == 204
    assert [x["id"] for x in (await client.get("/api/setup/robots")).json()] == ["AMR-01", "AMR-02", "AMR-03"]
