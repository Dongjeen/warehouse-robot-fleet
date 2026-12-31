"""First start: turn shared/layout/warehouse.json into published layout v1 and register
the three demo robots, so `docker compose up` shows a working warehouse right away.
After that the database is the source of truth and the JSON file is only used by the
simulator for the demo robots' start positions."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..layout import Layout as SeedLayout
from ..models import Layout, Robot
from . import service

log = logging.getLogger("setup.bootstrap")


async def bootstrap(db: AsyncSession, seed: SeedLayout) -> None:
    for r in seed.raw["robots"]:
        await db.execute(insert(Robot).values(
            id=r["id"], model=r["model"], max_speed_mps=r["max_speed_mps"],
            home_charger_key=r.get("home_charger"),
        ).on_conflict_do_nothing(index_elements=[Robot.id]))
    if (await db.execute(select(Layout.id).limit(1))).first() is not None:
        await db.commit()
        return

    log.info("no layout in the database yet: importing %s as version 1", seed.raw.get("name"))
    draft = await service.create_draft(db, from_published=False, name=seed.raw["name"],
                                       width_m=seed.width_m, height_m=seed.height_m)
    draft.grid_size_m = float(seed.raw.get("grid_size_m", 0.5))
    for z in seed.raw["zones"]:
        await service.create_zone(db, draft.id, {
            "key": z["id"], "type": z["type"], "name": z["name"], "rect": z.get("rect"),
            "points": z.get("points"), "bays": z.get("bays"), "levels": z.get("levels"),
        })
    await service.autofill_locations(db, draft.id, overwrite=False)
    await db.flush()
    await service.publish(db, draft.id)
    await db.commit()


async def ensure_demo_passwords(db: AsyncSession, secret: str, robot_ids: list[str]) -> list[str]:
    """Give each demo robot its own broker password, derived from MQTT_DEMO_ROBOT_SECRET.
    Runs on every start: a changed secret takes effect after a restart. A robot whose password
    was re-issued on the setup screen keeps that one."""
    from .mqtt_accounts import demo_password, hash_password, verify_password

    changed = []
    if not secret:
        log.warning("MQTT_DEMO_ROBOT_SECRET is empty: the demo robots can't log in to the broker")
        return changed
    for rid in robot_ids:
        robot = await db.get(Robot, rid)
        if robot is None or (robot.mqtt_password_hash and not robot.mqtt_password_is_demo):
            continue
        pw = demo_password(secret, rid)
        if robot.mqtt_password_hash and verify_password(pw, robot.mqtt_password_hash):
            continue
        robot.mqtt_password_hash = hash_password(pw)
        robot.mqtt_password_is_demo = True
        changed.append(rid)
    await db.commit()
    return changed
