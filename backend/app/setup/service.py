"""Database work for the setup screen. Every function takes an open AsyncSession; the
caller (api.py) commits and then tells the fleet to re-publish robot configs."""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fleet_schemas.topics import ROBOT_ID_RE

from .. import audit as audit_log
from ..models import Layout, MapImage, RackSlot, Robot, WmsLocation, Zone
from . import images
from .locations import parse_locations_csv, valid_code
from .robot_config import RobotSpec, ZoneSpec, build_configs
from .slots import default_access_side, default_bays, generate_slots, slot_code
from .validation import LayoutData, SlotData, ZoneData, validate

ZONE_TYPES = ("rack", "pickup", "dropoff", "charger", "no_go")
KEY_PREFIX = {"rack": "R", "pickup": "PK", "dropoff": "DO", "charger": "CHG", "no_go": "NG"}
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class SetupError(Exception):
    """A request that can't be done. `status` becomes the HTTP status code."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def audit(db: AsyncSession, action: str, target: str, detail: dict | None = None) -> None:
    """Hash-chained audit row; the actor is the logged-in admin (set by the login check)."""
    await audit_log.record(db, audit_log.current_actor(), action, target, detail)


# ====================================================================== layouts
async def get_layout(db: AsyncSession, layout_id: int, *, lock: bool = False) -> Layout:
    q = select(Layout).where(Layout.id == layout_id)
    if lock:
        q = q.with_for_update()
    layout = (await db.execute(q)).scalar_one_or_none()
    if layout is None:
        raise SetupError("layout not found", 404)
    return layout


async def get_draft_for_edit(db: AsyncSession, layout_id: int) -> Layout:
    layout = await get_layout(db, layout_id, lock=True)
    if layout.status != "draft":
        raise SetupError(f"layout {layout_id} is {layout.status}; published versions can't be changed. "
                         "Start a new draft instead.", 409)
    return layout


async def published_layout(db: AsyncSession) -> Layout | None:
    return (await db.execute(select(Layout).where(Layout.status == "published"))).scalar_one_or_none()


async def current_draft(db: AsyncSession) -> Layout | None:
    return (await db.execute(select(Layout).where(Layout.status == "draft"))).scalar_one_or_none()


async def list_layouts(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(select(Layout).order_by(Layout.id.desc()))).scalars().all()
    return [_layout_summary(r) for r in rows]


def _layout_summary(l: Layout) -> dict:
    return {
        "id": l.id, "name": l.name, "status": l.status, "version": l.version,
        "based_on_version": l.based_on_version, "width_m": l.width_m, "height_m": l.height_m,
        "grid_size_m": l.grid_size_m, "meters_per_px": l.meters_per_px,
        "map_image": _image_info(l),
        "updated_at": l.updated_at.isoformat() if l.updated_at else None,
        "published_at": l.published_at.isoformat() if l.published_at else None,
    }


def _image_info(l: Layout) -> dict | None:
    if l.map_image_id is None:
        return None
    return {"id": l.map_image_id, "url": f"/api/map-images/{l.map_image_id}"}


async def create_draft(db: AsyncSession, *, from_published: bool, name: str | None,
                       width_m: float | None, height_m: float | None) -> Layout:
    if await current_draft(db) is not None:
        raise SetupError("a draft already exists; finish or delete it first", 409)
    source = await published_layout(db) if from_published else None
    if from_published and source is None:
        raise SetupError("nothing is published yet; start a blank draft", 409)
    if source is None:
        draft = Layout(name=name or "New warehouse", status="draft", width_m=width_m or 40,
                       height_m=height_m or 24, grid_size_m=0.5)
        db.add(draft)
        await db.flush()
        return draft

    draft = Layout(name=name or source.name, status="draft", based_on_version=source.version,
                   width_m=source.width_m, height_m=source.height_m, grid_size_m=source.grid_size_m,
                   map_image_id=source.map_image_id, meters_per_px=source.meters_per_px)
    db.add(draft)
    await db.flush()
    # copy zones, slots and codes; slot ids change, so keep an old -> new map
    zones = (await db.execute(select(Zone).where(Zone.layout_id == source.id))).scalars().all()
    slot_map: dict[int, int] = {}
    for z in zones:
        nz = Zone(layout_id=draft.id, key=z.key, type=z.type, name=z.name, rect=z.rect, points=z.points,
                  heading_deg=z.heading_deg, bays=z.bays, levels=z.levels, access_side=z.access_side,
                  code_prefix=z.code_prefix)
        db.add(nz)
        await db.flush()
        for s in (await db.execute(select(RackSlot).where(RackSlot.zone_id == z.id))).scalars().all():
            ns = RackSlot(zone_id=nz.id, bay=s.bay, level=s.level, access_x=s.access_x, access_y=s.access_y)
            db.add(ns)
            await db.flush()
            slot_map[s.id] = ns.id
    for loc in (await db.execute(select(WmsLocation).where(WmsLocation.layout_id == source.id))).scalars().all():
        db.add(WmsLocation(layout_id=draft.id, code=loc.code, rack_slot_id=slot_map[loc.rack_slot_id]))
    await db.flush()
    return draft


async def delete_draft(db: AsyncSession, layout_id: int) -> None:
    layout = await get_draft_for_edit(db, layout_id)
    await db.delete(layout)


async def update_layout(db: AsyncSession, layout_id: int, patch: dict) -> Layout:
    layout = await get_draft_for_edit(db, layout_id)
    if "name" in patch:
        layout.name = patch["name"]
    if "grid_size_m" in patch:
        layout.grid_size_m = patch["grid_size_m"]
    for k in ("width_m", "height_m"):
        if k in patch:
            if layout.map_image_id is not None and layout.meters_per_px:
                raise SetupError("the size comes from the floor plan scale; change the scale instead")
            setattr(layout, k, patch[k])
    layout.updated_at = utcnow()
    return layout


async def set_map_image(db: AsyncSession, layout_id: int, data: bytes) -> Layout:
    layout = await get_draft_for_edit(db, layout_id)
    try:
        content_type, w, h = images.inspect_image(data)
    except images.ImageError as exc:
        raise SetupError(str(exc), 415) from exc
    img = MapImage(content_type=content_type, width_px=w, height_px=h,
                   sha256=hashlib.sha256(data).hexdigest(), data=data)
    db.add(img)
    await db.flush()
    layout.map_image_id = img.id
    layout.meters_per_px = None  # a new picture needs a new scale
    layout.updated_at = utcnow()
    return layout


async def remove_map_image(db: AsyncSession, layout_id: int) -> Layout:
    layout = await get_draft_for_edit(db, layout_id)
    layout.map_image_id = None
    layout.meters_per_px = None
    layout.updated_at = utcnow()
    return layout


async def set_scale(db: AsyncSession, layout_id: int, p1: list[float], p2: list[float], distance_m: float) -> Layout:
    """Two points clicked on the floor plan (in image pixels) and the real distance between them."""
    layout = await get_draft_for_edit(db, layout_id)
    if layout.map_image_id is None:
        raise SetupError("upload a floor plan first")
    px = math.dist(p1, p2)
    if px < 5:
        raise SetupError("pick two points that are further apart")
    img = await db.get(MapImage, layout.map_image_id)
    layout.meters_per_px = distance_m / px
    layout.width_m = round(img.width_px * layout.meters_per_px, 2)
    layout.height_m = round(img.height_px * layout.meters_per_px, 2)
    layout.updated_at = utcnow()
    return layout


# ====================================================================== zones
def _clean_geometry(z_type: str, rect: list[float] | None, points: list[list[float]] | None):
    if z_type == "no_go" and points:
        if len(points) < 3 or len(points) > 64:
            raise SetupError("a no-go polygon needs 3 to 64 points")
        if any(len(p) != 2 for p in points):
            raise SetupError("each polygon point must be [x, y]")
        return None, [[round(float(x), 3), round(float(y), 3)] for x, y in points]
    if rect is None or len(rect) != 4:
        raise SetupError("rect must be [x, y, width, height] in meters")
    x, y, w, h = (round(float(v), 3) for v in rect)
    if w <= 0 or h <= 0:
        raise SetupError("width and height must be above 0")
    return [x, y, w, h], None


async def _next_key(db: AsyncSession, layout_id: int, z_type: str) -> str:
    prefix = KEY_PREFIX[z_type]
    keys = set((await db.execute(select(Zone.key).where(Zone.layout_id == layout_id))).scalars().all())
    n = 1
    while f"{prefix}-{n}" in keys:
        n += 1
    return f"{prefix}-{n}"


async def create_zone(db: AsyncSession, layout_id: int, data: dict) -> Zone:
    layout = await get_draft_for_edit(db, layout_id)
    z_type = data["type"]
    if z_type not in ZONE_TYPES:
        raise SetupError(f"type must be one of {ZONE_TYPES}")
    rect, points = _clean_geometry(z_type, data.get("rect"), data.get("points"))
    key = data.get("key") or await _next_key(db, layout_id, z_type)
    if not KEY_RE.match(key):
        raise SetupError("key may only use letters, digits, - and _ (max 32)")
    if (await db.execute(select(Zone.id).where(Zone.layout_id == layout_id, Zone.key == key))).first():
        raise SetupError(f"key {key} is already used in this layout", 409)
    zone = Zone(layout_id=layout_id, key=key, type=z_type, name=data.get("name") or key, rect=rect, points=points,
                heading_deg=float(data.get("heading_deg") or 0) % 360)
    if z_type == "rack":
        zone.bays = data.get("bays") or default_bays(rect)
        zone.levels = data.get("levels") or 3
        zone.access_side = data.get("access_side") or default_access_side(rect)
        used = set((await db.execute(select(Zone.code_prefix).where(
            Zone.layout_id == layout_id, Zone.type == "rack"))).scalars().all())
        zone.code_prefix = _prefix(data.get("code_prefix"), key, used)
    db.add(zone)
    await db.flush()
    if z_type == "rack":
        await _regenerate_slots(db, zone)
    layout.updated_at = utcnow()
    return zone


def _prefix(value: str | None, key: str, used: set | None = None) -> str:
    """Letter used for the rack's WMS codes. Given one, or the last letter of the key
    (R-B -> B) if free, or the first letter no other rack uses."""
    if value:
        if not re.fullmatch(r"[A-Z]", value):
            raise SetupError("code prefix must be one capital letter A-Z")
        return value
    used = used or set()
    letters = [c for c in key.upper()[1:] if "A" <= c <= "Z"]
    if letters and letters[-1] not in used:
        return letters[-1]
    return next((c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in used), "Z")


async def update_zone(db: AsyncSession, zone_id: int, patch: dict) -> tuple[Zone, int]:
    """Returns the zone and how many WMS codes were dropped because their slot disappeared."""
    zone = await db.get(Zone, zone_id)
    if zone is None:
        raise SetupError("zone not found", 404)
    layout = await get_draft_for_edit(db, zone.layout_id)
    geometry_changed = False
    if "rect" in patch or "points" in patch:
        rect, points = _clean_geometry(zone.type, patch.get("rect", zone.rect), patch.get("points", zone.points))
        geometry_changed = rect != zone.rect or points != zone.points
        zone.rect, zone.points = rect, points
    if "key" in patch and patch["key"] != zone.key:
        if not KEY_RE.match(patch["key"]):
            raise SetupError("key may only use letters, digits, - and _ (max 32)")
        if (await db.execute(select(Zone.id).where(Zone.layout_id == zone.layout_id, Zone.key == patch["key"]))).first():
            raise SetupError(f"key {patch['key']} is already used in this layout", 409)
        zone.key = patch["key"]
    if "name" in patch:
        zone.name = patch["name"] or zone.key
    if "heading_deg" in patch:
        zone.heading_deg = float(patch["heading_deg"]) % 360
    dropped = 0
    if zone.type == "rack":
        for k in ("bays", "levels", "access_side"):
            if k in patch and patch[k] is not None and patch[k] != getattr(zone, k):
                setattr(zone, k, patch[k])
                geometry_changed = True
        if "code_prefix" in patch:
            zone.code_prefix = _prefix(patch["code_prefix"], zone.key)
        if geometry_changed:
            dropped = await _regenerate_slots(db, zone)
    layout.updated_at = utcnow()
    return zone, dropped


async def delete_zone(db: AsyncSession, zone_id: int) -> None:
    zone = await db.get(Zone, zone_id)
    if zone is None:
        raise SetupError("zone not found", 404)
    layout = await get_draft_for_edit(db, zone.layout_id)
    await db.delete(zone)
    layout.updated_at = utcnow()


async def _regenerate_slots(db: AsyncSession, zone: Zone) -> int:
    """Recreate a rack's slots after its shape changed. Codes are kept for every
    (bay, level) that still exists; returns how many codes were dropped."""
    old = (await db.execute(
        select(RackSlot.bay, RackSlot.level, WmsLocation.code)
        .join(WmsLocation, WmsLocation.rack_slot_id == RackSlot.id)
        .where(RackSlot.zone_id == zone.id)
    )).all()
    codes = {(b, l): c for b, l, c in old}
    await db.execute(delete(RackSlot).where(RackSlot.zone_id == zone.id))  # codes go with them (cascade)
    await db.flush()
    try:
        specs = generate_slots(zone.rect, zone.bays, zone.levels, zone.access_side)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc
    if len(specs) > 2000:
        raise SetupError("a rack can have at most 2000 slots")
    kept = 0
    for s in specs:
        slot = RackSlot(zone_id=zone.id, bay=s.bay, level=s.level, access_x=s.access_x, access_y=s.access_y)
        db.add(slot)
        code = codes.get((s.bay, s.level))
        if code:
            await db.flush()
            db.add(WmsLocation(layout_id=zone.layout_id, code=code, rack_slot_id=slot.id))
            kept += 1
    await db.flush()
    return len(codes) - kept


# ====================================================================== locations
async def _slots_with_codes(db: AsyncSession, layout_id: int):
    return (await db.execute(
        select(RackSlot, Zone.key, Zone.name, WmsLocation.code)
        .join(Zone, Zone.id == RackSlot.zone_id)
        .outerjoin(WmsLocation, WmsLocation.rack_slot_id == RackSlot.id)
        .where(Zone.layout_id == layout_id)
        .order_by(Zone.key, RackSlot.bay, RackSlot.level)
    )).all()


async def list_slots(db: AsyncSession, layout_id: int) -> list[dict]:
    await get_layout(db, layout_id)
    return [
        {"id": s.id, "rack_key": key, "rack_name": name, "bay": s.bay, "level": s.level,
         "access": [s.access_x, s.access_y], "code": code}
        for s, key, name, code in await _slots_with_codes(db, layout_id)
    ]


async def set_slot_code(db: AsyncSession, slot_id: int, code: str | None) -> dict:
    slot = await db.get(RackSlot, slot_id)
    if slot is None:
        raise SetupError("slot not found", 404)
    zone = await db.get(Zone, slot.zone_id)
    await get_draft_for_edit(db, zone.layout_id)
    await db.execute(delete(WmsLocation).where(WmsLocation.rack_slot_id == slot_id))
    if code:
        code = code.strip().upper()
        if not valid_code(code):
            raise SetupError("code must look like A-03-02 (letter, two digits, two digits)")
        taken = (await db.execute(select(WmsLocation).where(
            WmsLocation.layout_id == zone.layout_id, WmsLocation.code == code))).scalar_one_or_none()
        if taken:
            raise SetupError(f"{code} is already used by another slot", 409)
        db.add(WmsLocation(layout_id=zone.layout_id, code=code, rack_slot_id=slot_id))
    await db.flush()
    return {"slot_id": slot_id, "code": code or None}


async def import_locations(db: AsyncSession, layout_id: int, text: str, *, replace: bool) -> dict:
    """Apply a CSV. Bad rows are reported and skipped; good rows are applied.
    With replace=True all existing codes of this layout are removed first."""
    await get_draft_for_edit(db, layout_id)
    parsed = parse_locations_csv(text)
    errors = list(parsed.errors)
    rows = await _slots_with_codes(db, layout_id)
    by_key: dict[tuple[str, int, int], int] = {}
    for s, key, name, _ in rows:
        by_key[(key.upper(), s.bay, s.level)] = s.id
        by_key[(name.upper(), s.bay, s.level)] = s.id
    if replace:
        await db.execute(delete(WmsLocation).where(WmsLocation.layout_id == layout_id))
        await db.flush()
    existing = {c: sid for c, sid in (await db.execute(
        select(WmsLocation.code, WmsLocation.rack_slot_id).where(WmsLocation.layout_id == layout_id))).all()}
    applied = 0
    for r in parsed.rows:
        slot_id = by_key.get((r.rack.upper(), r.bay, r.level))
        if slot_id is None:
            errors.append({"line": r.line, "error": f"no slot {r.rack} bay {r.bay} level {r.level} in this layout"})
            continue
        owner = existing.get(r.code)
        if owner is not None and owner != slot_id:
            errors.append({"line": r.line, "error": f"{r.code} is already used by another slot"})
            continue
        await db.execute(delete(WmsLocation).where(WmsLocation.rack_slot_id == slot_id))
        existing = {c: s for c, s in existing.items() if s != slot_id}
        db.add(WmsLocation(layout_id=layout_id, code=r.code, rack_slot_id=slot_id))
        existing[r.code] = slot_id
        applied += 1
    await db.flush()
    unmapped = sum(1 for s in await list_slots(db, layout_id) if not s["code"])
    return {"applied": applied, "errors": errors[:200], "error_count": len(errors), "unmapped": unmapped}


async def autofill_locations(db: AsyncSession, layout_id: int, *, overwrite: bool) -> dict:
    """Give every slot a code from its rack's letter: A-<bay>-<level>."""
    await get_draft_for_edit(db, layout_id)
    zones = {z.id: z for z in (await db.execute(
        select(Zone).where(Zone.layout_id == layout_id, Zone.type == "rack"))).scalars().all()}
    if overwrite:
        await db.execute(delete(WmsLocation).where(WmsLocation.layout_id == layout_id))
        await db.flush()
    used = set((await db.execute(select(WmsLocation.code).where(WmsLocation.layout_id == layout_id))).scalars().all())
    filled, skipped = 0, []
    for s, key, _, code in await _slots_with_codes(db, layout_id):
        if code:
            continue
        new = slot_code(zones[s.zone_id].code_prefix or "A", s.bay, s.level)
        if s.bay > 99 or s.level > 99:
            skipped.append(f"{key} bay {s.bay} level {s.level}: number too large for the code format")
            continue
        if new in used:
            skipped.append(f"{key} bay {s.bay} level {s.level}: {new} already used (two racks share a letter?)")
            continue
        db.add(WmsLocation(layout_id=layout_id, code=new, rack_slot_id=s.id))
        used.add(new)
        filled += 1
    await db.flush()
    return {"filled": filled, "skipped": skipped[:50]}


async def export_locations_csv(db: AsyncSession, layout_id: int) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["location_code", "rack", "bay", "level", "access_x_m", "access_y_m"])
    for s in await list_slots(db, layout_id):
        w.writerow([s["code"] or "", s["rack_key"], s["bay"], s["level"], s["access"][0], s["access"][1]])
    return out.getvalue()


# ====================================================================== detail / validate / publish
def _zone_dict(z: Zone) -> dict:
    d = {"id": z.id, "key": z.key, "type": z.type, "name": z.name, "rect": z.rect, "points": z.points,
         "heading_deg": z.heading_deg}
    if z.type == "rack":
        d.update(bays=z.bays, levels=z.levels, access_side=z.access_side, code_prefix=z.code_prefix)
    return d


async def layout_detail(db: AsyncSession, layout_id: int) -> dict:
    layout = await get_layout(db, layout_id)
    zones = (await db.execute(select(Zone).where(Zone.layout_id == layout_id).order_by(Zone.type, Zone.key))).scalars().all()
    detail = _layout_summary(layout)
    if layout.map_image_id:
        img = await db.get(MapImage, layout.map_image_id)
        detail["map_image"].update(width_px=img.width_px, height_px=img.height_px)
    detail["zones"] = [_zone_dict(z) for z in zones]
    slots = await list_slots(db, layout_id)
    detail["slots"] = {"total": len(slots), "mapped": sum(1 for s in slots if s["code"])}
    return detail


async def _validation_input(db: AsyncSession, layout: Layout) -> LayoutData:
    zones = (await db.execute(select(Zone).where(Zone.layout_id == layout.id))).scalars().all()
    slots = await list_slots(db, layout.id)
    robots = (await db.execute(select(Robot.id, Robot.home_charger_key))).all()
    return LayoutData(
        width_m=layout.width_m, height_m=layout.height_m, grid_size_m=layout.grid_size_m,
        has_image=layout.map_image_id is not None, meters_per_px=layout.meters_per_px,
        zones=[ZoneData(key=z.key, type=z.type, name=z.name, rect=z.rect, points=z.points) for z in zones],
        slots=[SlotData(id=s["id"], rack_key=s["rack_key"], bay=s["bay"], level=s["level"],
                        access_x=s["access"][0], access_y=s["access"][1], code=s["code"]) for s in slots],
        robot_homes={rid: home for rid, home in robots},
    )


async def validate_layout(db: AsyncSession, layout_id: int) -> dict:
    layout = await get_layout(db, layout_id)
    return validate(await _validation_input(db, layout))


async def publish(db: AsyncSession, layout_id: int) -> Layout:
    layout = await get_draft_for_edit(db, layout_id)
    result = validate(await _validation_input(db, layout))
    if not result["ok"]:
        failed = [c["title"] for c in result["checks"] if not c["ok"] and c["severity"] == "error"]
        raise SetupError("validation failed: " + "; ".join(failed), 422)
    previous = await published_layout(db)
    next_version = ((await db.execute(select(func.max(Layout.version)))).scalar() or 0) + 1
    if previous is not None:
        previous.status = "archived"
        await db.flush()
    layout.status = "published"
    layout.version = next_version
    layout.published_at = utcnow()
    layout.updated_at = layout.published_at
    await audit(db, "layout.publish", f"layout:{layout.id}",
                {"version": next_version, "previous_version": previous.version if previous else None})
    return layout


async def public_layout(db: AsyncSession) -> dict | None:
    """The published layout in the shape the live dashboard draws."""
    layout = await published_layout(db)
    if layout is None:
        return None
    zones = (await db.execute(select(Zone).where(Zone.layout_id == layout.id).order_by(Zone.key))).scalars().all()
    robots = (await db.execute(select(Robot).order_by(Robot.id))).scalars().all()
    img = await db.get(MapImage, layout.map_image_id) if layout.map_image_id else None
    return {
        "version": layout.version, "name": layout.name, "width_m": layout.width_m, "height_m": layout.height_m,
        "grid_size_m": layout.grid_size_m, "published_at": layout.published_at.isoformat(),
        "map_image": ({"url": f"/api/map-images/{img.id}", "width_m": img.width_px * layout.meters_per_px,
                       "height_m": img.height_px * layout.meters_per_px} if img and layout.meters_per_px else None),
        "zones": [{"id": z.key, "type": z.type, "name": z.name, "rect": z.rect, "points": z.points,
                   "bays": z.bays, "heading_deg": z.heading_deg} for z in zones],
        "robots": [{"id": r.id, "model": r.model, "max_speed_mps": r.max_speed_mps} for r in robots],
    }


async def current_configs(db: AsyncSession) -> dict:
    """RobotConfig for every registered robot under the published layout ({} if none)."""
    layout = await published_layout(db)
    if layout is None:
        return {}
    zones = (await db.execute(select(Zone).where(Zone.layout_id == layout.id))).scalars().all()
    robots = (await db.execute(select(Robot))).scalars().all()
    return build_configs(
        layout_version=layout.version, published_at=layout.published_at, width_m=layout.width_m,
        height_m=layout.height_m, grid_size_m=layout.grid_size_m,
        zones=[ZoneSpec(key=z.key, type=z.type, rect=z.rect, points=z.points, heading_deg=z.heading_deg) for z in zones],
        robots=[RobotSpec(id=r.id, max_speed_mps=r.max_speed_mps, payload_kg=r.payload_kg,
                          battery_warn_pct=r.battery_warn_pct, battery_return_pct=r.battery_return_pct,
                          home_charger_key=r.home_charger_key) for r in robots],
    )


# ====================================================================== robots
def check_robot_fields(data: dict, existing: Robot | None = None) -> None:
    warn = data.get("battery_warn_pct", existing.battery_warn_pct if existing else 30)
    ret = data.get("battery_return_pct", existing.battery_return_pct if existing else 20)
    if ret >= warn:
        raise SetupError("return-to-charger level must be below the warning level")


async def create_robot(db: AsyncSession, data: dict, password_hash: str) -> Robot:
    rid = data["id"]
    if not ROBOT_ID_RE.match(rid):
        raise SetupError("robot id may only use letters, digits, - and _ (max 32)")
    if rid.upper().startswith("PKG-"):
        raise SetupError("robot ids starting with PKG- are kept for packaging-line PLC gateways")
    if rid.lower() == "backend":
        raise SetupError("that id is reserved")
    if await db.get(Robot, rid) is not None:
        raise SetupError(f"robot {rid} already exists", 409)
    check_robot_fields(data)
    robot = Robot(id=rid, model=data.get("model") or "SIM-AMR-100", max_speed_mps=data["max_speed_mps"],
                  payload_kg=data.get("payload_kg", 100), battery_warn_pct=data.get("battery_warn_pct", 30),
                  battery_return_pct=data.get("battery_return_pct", 20),
                  home_charger_key=data.get("home_charger_key") or None,
                  mqtt_password_hash=password_hash, credentials_issued_at=utcnow())
    db.add(robot)
    await audit(db, "robot.register", f"robot:{rid}", {k: v for k, v in data.items() if k != "id"})
    await db.flush()
    return robot


async def update_robot(db: AsyncSession, robot_id: str, patch: dict) -> Robot:
    robot = await db.get(Robot, robot_id)
    if robot is None:
        raise SetupError("robot not found", 404)
    check_robot_fields(patch, robot)
    for k, v in patch.items():
        setattr(robot, k, v if k != "home_charger_key" else (v or None))
    await audit(db, "robot.update", f"robot:{robot_id}", patch)
    return robot


async def delete_robot(db: AsyncSession, robot_id: str) -> None:
    robot = await db.get(Robot, robot_id)
    if robot is None:
        raise SetupError("robot not found", 404)
    await db.delete(robot)
    await audit(db, "robot.delete", f"robot:{robot_id}")


async def set_robot_password(db: AsyncSession, robot_id: str, password_hash: str) -> Robot:
    robot = await db.get(Robot, robot_id)
    if robot is None:
        raise SetupError("robot not found", 404)
    robot.mqtt_password_hash = password_hash
    robot.mqtt_password_is_demo = False
    robot.credentials_issued_at = utcnow()
    await audit(db, "robot.credentials", f"robot:{robot_id}", {"note": "password re-issued; old one stops working"})
    return robot


async def password_entries(db: AsyncSession) -> dict[str, str]:
    rows = (await db.execute(select(Robot.id, Robot.mqtt_password_hash).where(Robot.mqtt_password_hash.is_not(None)))).all()
    return {rid: h for rid, h in rows}


async def robots_for_setup(db: AsyncSession, configs: dict, online: dict[str, bool]) -> list[dict]:
    rows = (await db.execute(select(Robot).order_by(Robot.id))).scalars().all()
    out = []
    for r in rows:
        expected = configs.get(r.id)
        if expected is None:
            state = "no_layout"
        elif r.config_error and r.applied_config_id == expected.config_id:
            state = "failed"
        elif r.applied_config_id == expected.config_id:
            state = "applied"
        else:
            state = "pending"
        out.append({
            "id": r.id, "model": r.model, "max_speed_mps": r.max_speed_mps, "payload_kg": r.payload_kg,
            "battery_warn_pct": r.battery_warn_pct, "battery_return_pct": r.battery_return_pct,
            "home_charger_key": r.home_charger_key,
            "credentials": ("demo password" if r.mqtt_password_is_demo else "own password") if r.mqtt_password_hash
                           else "none yet",
            "credentials_issued_at": r.credentials_issued_at.isoformat() if r.credentials_issued_at else None,
            "online": online.get(r.id, False),
            "config": {"state": state, "expected_layout_version": expected.layout_version if expected else None,
                       "applied_layout_version": r.applied_layout_version,
                       "applied_at": r.applied_at.isoformat() if r.applied_at else None, "error": r.config_error},
        })
    return out


async def audit_entries(db: AsyncSession, limit: int = 50) -> list[dict]:
    return await audit_log.entries(db, limit=limit)

