"""Packaging-line PLC signals (phase 8): the message contract between the PLC gateway
(plc/plc_sim.py) and the backend (backend/app/lines).

A real line would be read from its PLC over OPC UA or Modbus by an edge gateway, which
publishes a small set of tags over MQTT. The tags follow OMAC **PackML** (ISA-TR88.00.02),
the state model and tag names that packaging machines commonly expose:

    PackML state      meaning here
    execute           producing
    idle              ready, not producing (no order, break)
    held              stopped by the machine or the operator (fault, e-stop, roll change)
    suspended         waiting for something outside the machine (no film, downstream full)
    stopped           stopped on purpose (changeover, cleaning, end of shift)
    aborted           stopped by a serious fault

    PackTag                         field
    Status.StateCurrent             state
    Status.UnitModeCurrent          mode
    Status.CurMachSpeed             cur_speed_ppm  (packs per minute)
    Status.MachSpeed                rated_speed_ppm  (the rated speed for this product)
    Admin.ProdProcessedCount        processed_count  (cumulative since the PLC started)
    Admin.ProdDefectiveCount        defective_count
    Admin.StopReason.ID             stop_reason

Counters are cumulative, as on a PLC: the backend takes the difference between two messages,
so a lost message loses nothing, and `boot_id` tells it when the PLC restarted and the
counters began again at 0.

Topics (the MQTT user name is the line id; the ACL lets a gateway write only its own line
and read nothing, so the dashboard can never send anything to a machine):

    wh/{site}/lines/{line_id}/tags     QoS 0, every second
    wh/{site}/lines/{line_id}/status   QoS 1, retained, also the Last Will ("offline")
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

LINE_ID_RE = re.compile(r"^PKG-[A-Za-z0-9_-]{1,28}$")
LINE_KINDS = {"tags", "status"}

PackMLState = Literal["execute", "idle", "held", "suspended", "stopped", "aborted"]
PACKML_STATES: tuple[str, ...] = get_args(PackMLState)
UnitMode = Literal["production", "maintenance", "manual"]

# Reject (defect) counters the inspection stations report, by cause.
DEFECT_KINDS = ("seal", "print", "weight", "zipper")


@dataclass(frozen=True)
class Reason:
    code: int
    label: str
    category: str  # down (unplanned: availability loss) | planned (not in planned production time)
    group: str  # fault | material | changeover | planned | unknown


# Admin.StopReason.ID values. 1xx machine faults, 2xx material flow, 3xx changeovers,
# 4xx planned stops, 900 = the machine stopped without a reason (someone has to classify it).
REASONS: dict[int, Reason] = {r.code: r for r in [
    Reason(101, "Film break", "down", "fault"),
    Reason(102, "Seal temperature out of range", "down", "fault"),
    Reason(103, "Cutter jam", "down", "fault"),
    Reason(104, "Zipper applicator fault", "down", "fault"),
    Reason(105, "Emergency stop", "down", "fault"),
    Reason(201, "Waiting for film roll (starved)", "down", "material"),
    Reason(202, "Case packer full (blocked)", "down", "material"),
    Reason(203, "No cartons", "down", "material"),
    Reason(301, "Product changeover", "down", "changeover"),
    Reason(302, "Roll change (splice)", "down", "changeover"),
    Reason(401, "Scheduled break", "planned", "planned"),
    Reason(402, "No production scheduled", "planned", "planned"),
    Reason(403, "Planned cleaning / maintenance", "planned", "planned"),
    Reason(900, "Unknown: stopped without a reason", "down", "unknown"),
]}
UNKNOWN_REASON = 900


def reason(code: int) -> Reason:
    return REASONS.get(code) or REASONS[UNKNOWN_REASON]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineTags(_Strict):
    """wh/{site}/lines/{line_id}/tags  (QoS 0, every second)"""

    ts: datetime
    seq: int = Field(ge=0)
    boot_id: str = Field(min_length=1, max_length=32)  # changes when the PLC restarts (counters reset)
    state: PackMLState
    mode: UnitMode = "production"
    stop_reason: int = Field(default=0, ge=0, le=9999)  # 0 = none
    cur_speed_ppm: float = Field(ge=0, le=2000)
    rated_speed_ppm: float = Field(gt=0, le=2000)
    processed_count: int = Field(ge=0)
    defective_count: int = Field(ge=0)
    defect_counts: dict[str, int] = Field(default_factory=dict)
    product: str = Field(min_length=1, max_length=40)
    work_order: str | None = Field(default=None, max_length=40)

    @field_validator("defect_counts")
    @classmethod
    def _known_defects(cls, v: dict[str, int]) -> dict[str, int]:
        unknown = set(v) - set(DEFECT_KINDS)
        if unknown:
            raise ValueError(f"unknown defect kinds: {sorted(unknown)}")
        if any(n < 0 for n in v.values()):
            raise ValueError("defect counts can't be negative")
        return v


class LineStatus(_Strict):
    """wh/{site}/lines/{line_id}/status  (QoS 1, retained, also the Last Will)"""

    state: Literal["online", "offline"]
    ts: datetime | None = None


def line_topic(site: str, line_id: str, kind: str) -> str:
    if kind not in LINE_KINDS:
        raise ValueError(f"unknown line topic kind: {kind}")
    return f"wh/{site}/lines/{line_id}/{kind}"


@dataclass(frozen=True)
class LineTopic:
    site: str
    line_id: str
    kind: str


def parse_line_topic(topic: str) -> LineTopic | None:
    """'wh/site01/lines/PKG-L1/tags' -> parts, or None."""
    parts = topic.split("/")
    if len(parts) != 5 or parts[0] != "wh" or parts[2] != "lines":
        return None
    if parts[4] not in LINE_KINDS or not LINE_ID_RE.match(parts[3]):
        return None
    return LineTopic(site=parts[1], line_id=parts[3], kind=parts[4])
