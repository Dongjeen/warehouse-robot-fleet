"""REST API for the packaging lines (phase 8).

    viewer    GET  /api/lines?window=shift|1h|8h|24h     every line: live state + OEE for the window
              GET  /api/lines/reasons                    the stop reason codes (Admin.StopReason.ID)
              GET  /api/lines/{id}?window=...            one line: OEE and losses, output per bucket,
                                                         stop timeline, Pareto of stop reasons, rejects
    operator  POST /api/lines/{id}/stops/{stop_id}/reason   give a stop its real reason (audited);
                                                         planned <-> unplanned needs an admin

There is deliberately no route that sends anything to a line: the dashboard only reads.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..auth import deps
from ..auth.tokens import Principal
from .service import LineError, reasons_wire

if TYPE_CHECKING:
    from .service import Lines

router = APIRouter(prefix="/api/lines", tags=["packaging lines"], dependencies=[Depends(deps.viewer)])
_ctx: dict = {}
WINDOW = Query("shift", pattern="^(shift|1h|8h|24h)$")
LINE_ID = r"^PKG-[A-Za-z0-9_-]{1,28}$"


def bind(lines_getter) -> None:
    _ctx["lines"] = lines_getter


def _lines() -> "Lines":
    return _ctx["lines"]()


async def _call(coro):
    try:
        return await coro
    except LineError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


class StopReason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason_code: int = Field(ge=1, le=9999)
    note: str | None = Field(default=None, max_length=200)


@router.get("")
async def lines_summary(window: str = WINDOW):
    return await _call(_lines().summary(window))


@router.get("/reasons")
async def stop_reasons():
    return reasons_wire()


@router.get("/{line_id}")
async def line_detail(line_id: str, window: str = WINDOW):
    if not re.match(LINE_ID, line_id):
        raise HTTPException(404, "line not found")
    return await _call(_lines().detail(line_id, window))


@router.post("/{line_id}/stops/{stop_id}/reason")
async def classify_stop(line_id: str, stop_id: int, body: StopReason, p: Principal = Depends(deps.operator)):
    return await _call(_lines().classify(line_id, stop_id, body.reason_code, body.note, p.role))
