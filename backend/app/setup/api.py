"""REST API for the setup (commissioning) screen: /api/setup/*

Every route needs a logged-in user with the admin role (auth/deps.py): commissioning
changes what every robot does, and it hands out robot passwords.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..auth import deps
from ..db import SessionLocal
from ..live import LiveHub
from . import service
from .mqtt_accounts import hash_password, new_password
from .service import SetupError

if TYPE_CHECKING:
    from ..fleet import Fleet

router = APIRouter(prefix="/api/setup", tags=["setup"], dependencies=[Depends(deps.admin)])
_ctx: dict = {}


def bind(fleet_getter, hub: LiveHub) -> None:
    _ctx["fleet"] = fleet_getter
    _ctx["hub"] = hub


def _fleet() -> "Fleet":
    return _ctx["fleet"]()


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


Meters = Annotated[float, Field(ge=0, le=10_000)]


class NewLayout(_In):
    from_published: bool = True
    name: str | None = Field(default=None, max_length=80)
    width_m: float | None = Field(default=None, gt=0, le=10_000)
    height_m: float | None = Field(default=None, gt=0, le=10_000)


class LayoutPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    width_m: float | None = Field(default=None, gt=0, le=10_000)
    height_m: float | None = Field(default=None, gt=0, le=10_000)
    grid_size_m: float | None = Field(default=None, ge=0.1, le=5)


class Scale(_In):
    p1: list[float] = Field(min_length=2, max_length=2)
    p2: list[float] = Field(min_length=2, max_length=2)
    distance_m: float = Field(gt=0, le=10_000)


Side = Literal["north", "south", "east", "west"]


class ZoneIn(_In):
    type: Literal["rack", "pickup", "dropoff", "charger", "no_go"]
    key: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=80)
    rect: list[Meters] | None = Field(default=None, min_length=4, max_length=4)
    points: list[list[Meters]] | None = Field(default=None, max_length=64)
    heading_deg: float = 0
    bays: int | None = Field(default=None, ge=1, le=99)
    levels: int | None = Field(default=None, ge=1, le=20)
    access_side: Side | None = None
    code_prefix: str | None = Field(default=None, max_length=1)

    @model_validator(mode="after")
    def _shape(self):
        if self.rect is None and not self.points:
            raise ValueError("give rect [x, y, w, h] or points (no-go polygon)")
        if self.points and self.type != "no_go":
            raise ValueError("only no-go zones can be polygons")
        return self


class ZonePatch(_In):
    key: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=80)
    rect: list[Meters] | None = Field(default=None, min_length=4, max_length=4)
    points: list[list[Meters]] | None = Field(default=None, max_length=64)
    heading_deg: float | None = None
    bays: int | None = Field(default=None, ge=1, le=99)
    levels: int | None = Field(default=None, ge=1, le=20)
    access_side: Side | None = None
    code_prefix: str | None = Field(default=None, max_length=1)


class SlotCode(_In):
    code: str | None = Field(default=None, max_length=32)


class RobotIn(_In):
    id: str = Field(min_length=1, max_length=32)
    model: str = Field(default="SIM-AMR-100", max_length=64)
    max_speed_mps: float = Field(gt=0, le=5)
    payload_kg: float = Field(default=100, ge=0, le=5000)
    battery_warn_pct: float = Field(default=30, ge=1, le=99)
    battery_return_pct: float = Field(default=20, ge=1, le=99)
    home_charger_key: str | None = Field(default=None, max_length=32)


class RobotPatch(_In):
    model: str | None = Field(default=None, max_length=64)
    max_speed_mps: float | None = Field(default=None, gt=0, le=5)
    payload_kg: float | None = Field(default=None, ge=0, le=5000)
    battery_warn_pct: float | None = Field(default=None, ge=1, le=99)
    battery_return_pct: float | None = Field(default=None, ge=1, le=99)
    home_charger_key: str | None = Field(default=None, max_length=32)


def _patch(model: BaseModel) -> dict:
    return model.model_dump(exclude_unset=True)


async def _run(fn, *, reload: bool = False):
    """Run `fn(db)` in one transaction. SetupError -> HTTP error. Optionally refresh the fleet."""
    async with SessionLocal() as db:
        try:
            result = await fn(db)
            await db.commit()
        except SetupError as exc:
            await db.rollback()
            raise HTTPException(exc.status, str(exc)) from exc
    if reload:
        await _fleet().reload()
    return result


# ------------------------------------------------------------------ layouts
@router.get("/layouts")
async def list_layouts():
    return await _run(service.list_layouts)


@router.post("/layouts", status_code=201)
async def create_layout(body: NewLayout):
    async def fn(db):
        draft = await service.create_draft(db, from_published=body.from_published, name=body.name,
                                           width_m=body.width_m, height_m=body.height_m)
        return draft.id
    layout_id = await _run(fn)
    return await _run(lambda db: service.layout_detail(db, layout_id))


@router.get("/layouts/{layout_id}")
async def get_layout(layout_id: int):
    return await _run(lambda db: service.layout_detail(db, layout_id))


@router.patch("/layouts/{layout_id}")
async def patch_layout(layout_id: int, body: LayoutPatch):
    await _run(lambda db: service.update_layout(db, layout_id, _patch(body)))
    return await get_layout(layout_id)


@router.delete("/layouts/{layout_id}", status_code=204)
async def delete_layout(layout_id: int):
    await _run(lambda db: service.delete_draft(db, layout_id))
    return Response(status_code=204)


@router.put("/layouts/{layout_id}/map-image")
async def upload_map_image(layout_id: int, request: Request):
    """Raw PNG or JPEG bytes as the request body (no multipart), at most 8 MB."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(413, "file is larger than 8 MB")
    await _run(lambda db: service.set_map_image(db, layout_id, bytes(data)))
    return await get_layout(layout_id)


@router.delete("/layouts/{layout_id}/map-image")
async def delete_map_image(layout_id: int):
    await _run(lambda db: service.remove_map_image(db, layout_id))
    return await get_layout(layout_id)


@router.post("/layouts/{layout_id}/scale")
async def set_scale(layout_id: int, body: Scale):
    await _run(lambda db: service.set_scale(db, layout_id, body.p1, body.p2, body.distance_m))
    return await get_layout(layout_id)


# ------------------------------------------------------------------ zones
@router.post("/layouts/{layout_id}/zones", status_code=201)
async def create_zone(layout_id: int, body: ZoneIn):
    zone = await _run(lambda db: service.create_zone(db, layout_id, body.model_dump()))
    return service._zone_dict(zone)


@router.patch("/zones/{zone_id}")
async def patch_zone(zone_id: int, body: ZonePatch):
    zone, dropped = await _run(lambda db: service.update_zone(db, zone_id, _patch(body)))
    return {**service._zone_dict(zone), "codes_dropped": dropped}


@router.delete("/zones/{zone_id}", status_code=204)
async def delete_zone(zone_id: int):
    await _run(lambda db: service.delete_zone(db, zone_id))
    return Response(status_code=204)


# ------------------------------------------------------------------ WMS locations
@router.get("/layouts/{layout_id}/slots")
async def list_slots(layout_id: int):
    return await _run(lambda db: service.list_slots(db, layout_id))


@router.put("/slots/{slot_id}/location")
async def set_slot_code(slot_id: int, body: SlotCode):
    return await _run(lambda db: service.set_slot_code(db, slot_id, body.code))


@router.post("/layouts/{layout_id}/locations/import")
async def import_locations(layout_id: int, request: Request, replace: bool = Query(False)):
    """CSV text as the request body: location_code,rack,bay,level"""
    raw = await request.body()
    if len(raw) > 2_000_000:
        raise HTTPException(413, "CSV is larger than 2 MB")
    try:
        csv_text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "CSV must be UTF-8 text") from exc
    return await _run(lambda db: service.import_locations(db, layout_id, csv_text, replace=replace))


@router.post("/layouts/{layout_id}/locations/autofill")
async def autofill_locations(layout_id: int, overwrite: bool = Query(False)):
    return await _run(lambda db: service.autofill_locations(db, layout_id, overwrite=overwrite))


@router.get("/layouts/{layout_id}/locations.csv")
async def export_locations(layout_id: int):
    text = await _run(lambda db: service.export_locations_csv(db, layout_id))
    return Response(text, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="locations-layout-{layout_id}.csv"'})


# ------------------------------------------------------------------ validate & publish
@router.post("/layouts/{layout_id}/validate")
async def validate_layout(layout_id: int):
    return await _run(lambda db: service.validate_layout(db, layout_id))


@router.post("/layouts/{layout_id}/publish")
async def publish_layout(layout_id: int):
    layout = await _run(lambda db: service.publish(db, layout_id), reload=True)
    await _ctx["hub"].broadcast({"type": "layout_published", "version": layout.version})
    return {"id": layout.id, "version": layout.version, "published_at": layout.published_at.isoformat(),
            "robots_sent": sorted(_fleet().configs)}


# ------------------------------------------------------------------ robots
async def _robots_payload() -> list[dict]:
    f = _fleet()
    online = {rid: s.online for rid, s in f.snapshots.items()}
    return await _run(lambda db: service.robots_for_setup(db, f.configs, online))


@router.get("/robots")
async def list_robots():
    return await _robots_payload()


def _credentials(robot_id: str, password: str) -> dict:
    """Shown once. The simulator command starts a virtual robot with exactly these credentials."""
    return {
        "username": robot_id,
        "password": password,
        "broker": "mqtts://mqtt:8883 inside Docker Compose, mqtts://localhost:8883 from your computer (TLS only)",
        "ca_certificate": "trust the CA in the pki-public volume (scripts/export-ca.sh writes it to ./ca.crt)",
        "topic_prefix": f"wh/{_fleet().settings.site_id}/robots/{robot_id}/",
        "simulator_command": (f"docker compose run -d --name sim-{robot_id} -e SIM_ROBOT_ID={robot_id} "
                              f"-e SIM_ROBOT_PASSWORD='{password}' simulator"),
        "note": "This password is shown only once. Only its hash is stored.",
    }


@router.post("/robots", status_code=201)
async def create_robot(body: RobotIn):
    password = new_password()
    await _run(lambda db: service.create_robot(db, body.model_dump(), hash_password(password)), reload=True)
    await _ctx["hub"].broadcast({"type": "robots_changed"})
    robot = next(r for r in await _robots_payload() if r["id"] == body.id)
    return {"robot": robot, "credentials": _credentials(body.id, password)}


@router.patch("/robots/{robot_id}")
async def patch_robot(robot_id: str, body: RobotPatch):
    await _run(lambda db: service.update_robot(db, robot_id, _patch(body)), reload=True)
    await _ctx["hub"].broadcast({"type": "robots_changed"})
    return next(r for r in await _robots_payload() if r["id"] == robot_id)


@router.delete("/robots/{robot_id}", status_code=204)
async def delete_robot(robot_id: str):
    await _run(lambda db: service.delete_robot(db, robot_id), reload=True)
    await _ctx["hub"].broadcast({"type": "robots_changed"})
    return Response(status_code=204)


@router.post("/robots/{robot_id}/credentials")
async def reissue_credentials(robot_id: str):
    password = new_password()
    await _run(lambda db: service.set_robot_password(db, robot_id, hash_password(password)), reload=True)
    return {"credentials": _credentials(robot_id, password)}


@router.get("/audit")
async def audit(limit: int = Query(50, le=500)):
    return await _run(lambda db: service.audit_entries(db, limit))
