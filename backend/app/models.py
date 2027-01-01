from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Robot(Base):
    """Registered robots. Added on the commissioning screen (step 4); the three demo
    robots from shared/layout/warehouse.json are inserted on first start."""

    __tablename__ = "robots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    model: Mapped[str] = mapped_column(String(64))
    max_speed_mps: Mapped[float] = mapped_column(Float)
    payload_kg: Mapped[float] = mapped_column(Float, server_default="100")
    battery_warn_pct: Mapped[float] = mapped_column(Float, server_default="30")
    battery_return_pct: Mapped[float] = mapped_column(Float, server_default="20")
    home_charger_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # PBKDF2 hash in Mosquitto's own format. The plain password is shown once and never stored.
    # Demo robots get a password derived from MQTT_DEMO_ROBOT_SECRET (mqtt_password_is_demo),
    # different for each robot, until someone re-issues it on the setup screen.
    mqtt_password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mqtt_password_is_demo: Mapped[bool] = mapped_column(server_default="false")
    credentials_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_config_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    applied_layout_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    config_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # operations (phase 6). maintenance: no work, held in place. paused: an operator stopped it.
    mode: Mapped[str] = mapped_column(String(16), server_default="active")  # active | maintenance
    mode_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    mode_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mode_changed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    paused: Mapped[bool] = mapped_column(server_default="false")
    # set while the robot is held for any reason (own pause, fleet pause, maintenance); the time
    # a task spends held doesn't count towards its delay alert or its timeout (Task.paused_s)
    held_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RobotState(Base):
    """One row per robot, overwritten by every accepted telemetry message."""

    __tablename__ = "robot_state"

    robot_id: Mapped[str] = mapped_column(ForeignKey("robots.id", ondelete="CASCADE"), primary_key=True)
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    heading_deg: Mapped[float] = mapped_column(Float)
    speed_mps: Mapped[float] = mapped_column(Float)
    battery_pct: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))
    online: Mapped[bool] = mapped_column(default=True)
    current_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    robot_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TelemetrySample(Base):
    """Thinned history: one row per robot every few seconds."""

    __tablename__ = "telemetry_samples"
    __table_args__ = (Index("ix_samples_robot_ts", "robot_id", "ts"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    robot_id: Mapped[str] = mapped_column(ForeignKey("robots.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    battery_pct: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))


class Event(Base):
    """Warnings, state changes and rejected messages."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    robot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    type: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# Commissioning (setup screen). Coordinates are meters, origin top-left.
# --------------------------------------------------------------------------


class MapImage(Base):
    """Uploaded floor plan (PNG or JPEG). Shared by every layout version that uses it."""

    __tablename__ = "map_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    content_type: Mapped[str] = mapped_column(String(32))
    width_px: Mapped[int] = mapped_column(Integer)
    height_px: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Layout(Base):
    """One version of the warehouse map. Only a draft can be edited; publishing gives it
    the next version number, and the previous published version becomes archived."""

    __tablename__ = "layouts"
    __table_args__ = (
        # at most one draft at a time, and version numbers never repeat
        Index("uq_layouts_one_draft", "status", unique=True, postgresql_where=text("status = 'draft'")),
        UniqueConstraint("version", name="uq_layouts_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))  # draft | published | archived
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    based_on_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width_m: Mapped[float] = mapped_column(Float)
    height_m: Mapped[float] = mapped_column(Float)
    grid_size_m: Mapped[float] = mapped_column(Float, server_default="0.5")
    map_image_id: Mapped[int | None] = mapped_column(ForeignKey("map_images.id"), nullable=True)
    meters_per_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Zone(Base):
    """Everything drawn in step 2: racks, pickup and drop-off points, chargers, no-go areas."""

    __tablename__ = "zones"
    __table_args__ = (UniqueConstraint("layout_id", "key", name="uq_zones_layout_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    layout_id: Mapped[int] = mapped_column(ForeignKey("layouts.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(32))  # stable id shown to people, e.g. R-A, CHG-1
    type: Mapped[str] = mapped_column(String(16))  # rack | pickup | dropoff | charger | no_go
    name: Mapped[str] = mapped_column(String(80))
    rect: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [x, y, w, h]
    points: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [[x, y], ...] for no-go polygons
    heading_deg: Mapped[float] = mapped_column(Float, server_default="0")
    # racks only
    bays: Mapped[int | None] = mapped_column(Integer, nullable=True)
    levels: Mapped[int | None] = mapped_column(Integer, nullable=True)
    access_side: Mapped[str | None] = mapped_column(String(8), nullable=True)  # north|south|east|west
    code_prefix: Mapped[str | None] = mapped_column(String(1), nullable=True)  # letter used for WMS codes


class RackSlot(Base):
    """One storage cell of a rack (bay x level), with the point where a robot stops."""

    __tablename__ = "rack_slots"
    __table_args__ = (UniqueConstraint("zone_id", "bay", "level", name="uq_slots_zone_bay_level"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("zones.id", ondelete="CASCADE"), index=True)
    bay: Mapped[int] = mapped_column(Integer)
    level: Mapped[int] = mapped_column(Integer)
    access_x: Mapped[float] = mapped_column(Float)
    access_y: Mapped[float] = mapped_column(Float)


class WmsLocation(Base):
    """WMS location code (e.g. A-03-02) mapped to a rack slot, per layout version."""

    __tablename__ = "wms_locations"
    __table_args__ = (
        UniqueConstraint("layout_id", "code", name="uq_wms_layout_code"),
        UniqueConstraint("rack_slot_id", name="uq_wms_slot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    layout_id: Mapped[int] = mapped_column(ForeignKey("layouts.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(32))
    rack_slot_id: Mapped[int] = mapped_column(ForeignKey("rack_slots.id", ondelete="CASCADE"))


class AuditLog(Base):
    """Who did what and when: logins, layout publishes, robot credentials, orders, refused
    WMS signatures. Append-only (a database trigger refuses UPDATE and DELETE) and hash-chained:
    each row stores the SHA-256 of its own content plus the previous row's hash, so editing or
    removing a row in the middle breaks every hash after it (see app/audit.py)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(128))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    prev_hash: Mapped[str] = mapped_column(String(64), server_default="")
    row_hash: Mapped[str] = mapped_column(String(64), server_default="")


# --------------------------------------------------------------------------
# Login (phase 5): dashboard users and their refresh sessions; seen WMS nonces.
# --------------------------------------------------------------------------

ROLES = ("viewer", "operator", "admin")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))
    disabled: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RefreshSession(Base):
    """One row per refresh token ever issued. The browser holds the random token in an HttpOnly
    cookie; the database keeps only its SHA-256. Every refresh revokes the old row and makes a new
    one in the same `family`. If a revoked token is used again, someone copied it: the whole
    family (that login) is revoked and the user has to log in again."""

    __tablename__ = "refresh_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    family: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class SeenNonce(Base):
    """Nonces of signed WMS requests from the last few minutes. A second request with the same
    nonce is a replay. Rows older than the signature window are deleted."""

    __tablename__ = "seen_nonces"

    key_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


# --------------------------------------------------------------------------
# Orders (phase 4): WMS orders, the tasks robots get for them, and the webhook outbox.
# --------------------------------------------------------------------------

ACTIVE_TASK_STATUSES = ("sent", "accepted", "picking", "delivering")
_ACTIVE_TASK_SQL = "status IN ('sent', 'accepted', 'picking', 'delivering')"


class Order(Base):
    """An order from the WMS: bring the item in one location to a drop-off point.
    `wms_order_id` is unique, so the same order sent twice is stored once."""

    __tablename__ = "orders"
    __table_args__ = (Index("ix_orders_status_priority", "status", "priority", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wms_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))  # same id + different body -> 409
    source: Mapped[str] = mapped_column(String(16), server_default="wms")  # wms | ui
    location_code: Mapped[str] = mapped_column(String(32))
    priority: Mapped[int] = mapped_column(Integer, server_default="5")  # 1 (low) .. 9 (urgent)
    status: Mapped[str] = mapped_column(String(16))  # see app/orders/states.py
    # resolved from the published layout when the order arrives (and again before each assignment)
    layout_version: Mapped[int] = mapped_column(Integer)
    rack_key: Mapped[str] = mapped_column(String(32))
    bay: Mapped[int] = mapped_column(Integer)
    level: Mapped[int] = mapped_column(Integer)
    pickup_x: Mapped[float] = mapped_column(Float)
    pickup_y: Mapped[float] = mapped_column(Float)
    dropoff_key: Mapped[str] = mapped_column(String(32))
    dropoff_x: Mapped[float] = mapped_column(Float)
    dropoff_y: Mapped[float] = mapped_column(Float)
    dropoff_requested: Mapped[bool] = mapped_column(server_default="false")  # WMS chose the drop-off
    robot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # robot of the latest task
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")  # tasks that failed or timed out
    fail_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Task(Base):
    """One job given to one robot for an order. A re-assigned order has several tasks.
    The partial unique indexes make it impossible, even with concurrent writers, for a robot
    to hold two active tasks or for an order to be with two robots at once."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("uq_tasks_active_robot", "robot_id", unique=True, postgresql_where=text(_ACTIVE_TASK_SQL)),
        Index("uq_tasks_active_order", "order_id", unique=True, postgresql_where=text(_ACTIVE_TASK_SQL)),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    robot_id: Mapped[str] = mapped_column(ForeignKey("robots.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(16), server_default="pick")
    # sent -> accepted -> picking -> delivering -> done, or failed / timed_out / cancelled
    status: Mapped[str] = mapped_column(String(16))
    cmd_id: Mapped[str] = mapped_column(String(40), unique=True)
    layout_version: Mapped[int] = mapped_column(Integer)
    cost_m: Mapped[float] = mapped_column(Float)  # path length robot -> pickup -> drop-off
    route: Mapped[dict] = mapped_column(JSON)  # {"to_pickup": [[x, y], ...], "to_dropoff": [...], "home": [...]}
    sends: Mapped[int] = mapped_column(Integer, server_default="1")
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fail_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    paused_s: Mapped[float] = mapped_column(Float, server_default="0")  # time the robot was held

    @property
    def wire_id(self) -> str:
        return f"T-{self.id}"


class OrderEvent(Base):
    """Timeline of one order: every status change, with the robot and the reason."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16))
    robot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebhookOutbox(Base):
    """Status changes waiting to be sent to the WMS. Written in the same transaction as the
    change itself (transactional outbox), so a crash can't lose or invent a notification."""

    __tablename__ = "webhook_outbox"
    __table_args__ = (Index("ix_outbox_pending", "next_attempt_at", postgresql_where=text("delivered_at IS NULL")),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    payload: Mapped[dict] = mapped_column(JSON)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# Operations (phase 6): fleet pause and alerts.
# --------------------------------------------------------------------------


class FleetControl(Base):
    """One row: is the whole fleet paused? (Orders still arrive; nothing is assigned.)"""

    __tablename__ = "fleet_control"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paused: Mapped[bool] = mapped_column(server_default="false")
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(120), nullable=True)


class Alert(Base):
    """A problem someone should look at. Opened by the rules in app/ops/alerts.py (low battery,
    no response for 30 s, task taking too long, ...) and closed by the same rules when the problem
    goes away; alerts that are about something that happened (an order failed) stay open until an
    operator acknowledges them. `key` = kind + robot + order: one open alert per problem."""

    __tablename__ = "alerts"
    __table_args__ = (
        Index("uq_alerts_open_key", "key", unique=True, postgresql_where=text("resolved_at IS NULL")),
        Index("ix_alerts_opened", "opened_at"),
        Index("ix_alerts_robot", "robot_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))  # info | warning | error
    robot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message: Mapped[str] = mapped_column(String(200))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


# ====================================================================== packaging lines (phase 8)
class Line(Base):
    """A packaging line whose PLC gateway sends PackML tags (shared/fleet_schemas/plc.py).
    The demo lines come from shared/layout/lines.json on first start."""

    __tablename__ = "lines"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # PKG-L1
    name: Mapped[str] = mapped_column(String(80))
    # PBKDF2 hash of the gateway's broker password (derived from MQTT_DEMO_PLC_SECRET)
    mqtt_password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LineState(Base):
    """Latest accepted tags of each line, overwritten every second."""

    __tablename__ = "line_state"

    line_id: Mapped[str] = mapped_column(ForeignKey("lines.id", ondelete="CASCADE"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    seq: Mapped[int] = mapped_column(BigInteger)
    boot_id: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))  # PackML state
    mode: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(16))  # running | down | planned
    reason_code: Mapped[int] = mapped_column(Integer)
    cur_speed_ppm: Mapped[float] = mapped_column(Float)
    rated_speed_ppm: Mapped[float] = mapped_column(Float)
    processed_count: Mapped[int] = mapped_column(BigInteger)
    defective_count: Mapped[int] = mapped_column(BigInteger)
    defect_counts: Mapped[dict] = mapped_column(JSON, default=dict)
    product: Mapped[str] = mapped_column(String(40))
    work_order: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    online: Mapped[bool] = mapped_column(default=True)


class LineMinute(Base):
    """Production per line and calendar minute: running time, ideal packs for that time, good
    packs and rejects by cause. OEE for any window is a sum over these rows plus the stops."""

    __tablename__ = "line_minutes"

    line_id: Mapped[str] = mapped_column(ForeignKey("lines.id", ondelete="CASCADE"), primary_key=True)
    minute: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    run_s: Mapped[float] = mapped_column(Float, server_default="0")
    ideal: Mapped[float] = mapped_column(Float, server_default="0")
    good: Mapped[int] = mapped_column(Integer, server_default="0")
    rejects: Mapped[int] = mapped_column(Integer, server_default="0")
    rej_seal: Mapped[int] = mapped_column(Integer, server_default="0")
    rej_print: Mapped[int] = mapped_column(Integer, server_default="0")
    rej_weight: Mapped[int] = mapped_column(Integer, server_default="0")
    rej_zipper: Mapped[int] = mapped_column(Integer, server_default="0")


class LineStop(Base):
    """A time the line was not running: unplanned (down), planned, or no PLC data. At most one
    open stop (ended_at NULL) per line. An operator can correct the reason; the PLC's own reason
    stays in plc_reason_code and the change is in the audit log."""

    __tablename__ = "line_stops"
    __table_args__ = (
        Index("ix_line_stops_line_start", "line_id", "started_at"),
        Index("uq_line_stops_open", "line_id", unique=True, postgresql_where=text("ended_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("lines.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(16))  # down | planned | no_data
    reason_code: Mapped[int] = mapped_column(Integer)
    plc_reason_code: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    product: Mapped[str | None] = mapped_column(String(40), nullable=True)
    classified_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    classified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
