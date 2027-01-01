export type RobotStatus = "idle" | "moving" | "working" | "charging" | "error" | "paused" | "offline";

export interface RobotState {
  robot_id: string;
  x: number;
  y: number;
  heading_deg: number;
  speed_mps: number;
  battery_pct: number;
  status: RobotStatus;
  task_id: string | null;
  seq: number;
  last_seen_at: string;
  mode?: "active" | "maintenance";
  paused?: boolean; // paused by an operator (this robot)
  held?: boolean; // should stand still now: own pause, fleet pause or maintenance
}

export type Severity = "info" | "warning" | "error";

export interface Alert {
  id: number;
  kind: string;
  severity: Severity;
  robot_id: string | null;
  order_id: number | null;
  message: string;
  detail: Record<string, unknown>;
  opened_at: string;
  updated_at: string;
  resolved_at: string | null;
  acked_at: string | null;
  acked_by: string | null;
  needs_ack: boolean; // closes only when someone acknowledges it
}

export interface RobotOps {
  mode: "active" | "maintenance";
  mode_reason: string | null;
  mode_changed_at: string | null;
  mode_changed_by: string | null;
  paused: boolean;
  held: boolean;
  held_since: string | null;
  trip: { id: string; purpose: "charge" | "park"; target: XY; spot: string | null; acked: boolean; started_at: string } | null;
  parked: boolean;
  waiting_for_charger: boolean;
  charge_until_full: boolean;
  busy_reason: string | null;
}

export interface FleetState {
  paused: boolean;
  paused_at: string | null;
  paused_by: string | null;
  reason: string | null;
  robots: Record<string, RobotOps>;
}

export interface RobotDetail {
  robot: {
    id: string; model: string; max_speed_mps: number; payload_kg: number; battery_warn_pct: number;
    battery_return_pct: number; home_charger: string | null; applied_layout_version: number | null;
    applied_config_id: string | null; applied_at: string | null; config_error: string | null;
    config_current: boolean; published_layout_version: number | null;
  };
  state: RobotState | null;
  ops: RobotOps;
  fleet_paused: boolean;
  task: {
    id: string; status: string; order_id: number; wms_order_id: string; location_code: string; dropoff: string;
    order_status: OrderStatus; cost_m: number; assigned_at: string; paused_s: number;
  } | null;
  battery: { ts: string; battery_pct: number; status: string }[];
  alerts: Alert[];
  events: FleetEvent[];
  tasks_done: { minutes: number; done: number; failed: number };
}

export type ZoneType = "rack" | "charger" | "dropoff" | "pickup" | "no_go";

export type Rect = [number, number, number, number]; // x, y, width, height in meters
export type Pt = [number, number];

export interface Zone {
  id: string; // the zone key, e.g. R-A
  type: ZoneType;
  name: string;
  rect: Rect | null;
  points: Pt[] | null; // no-go polygons
  bays?: number | null;
  heading_deg?: number;
}

export interface Layout {
  version: number;
  name: string;
  width_m: number;
  height_m: number;
  grid_size_m: number;
  published_at?: string;
  map_image: { url: string; width_m: number; height_m: number } | null;
  zones: Zone[];
  robots: { id: string; model: string; max_speed_mps: number }[];
}

export interface FleetEvent {
  id: number;
  robot_id: string | null;
  type: string;
  severity: "info" | "warning" | "error";
  payload: Record<string, unknown>;
  created_at: string;
}

export type OrderStatus =
  | "received"
  | "assigned"
  | "picking"
  | "delivering"
  | "completed"
  | "requeued"
  | "failed"
  | "cancelled";

export type XY = [number, number];

export interface Order {
  id: number;
  wms_order_id: string;
  source: "wms" | "ui";
  location_code: string;
  priority: number;
  status: OrderStatus;
  robot_id: string | null;
  attempts: number;
  dropoff: string;
  pickup_xy: XY;
  dropoff_xy: XY;
  rack: string;
  bay: number;
  level: number;
  fail_reason: string | null;
  created_at: string;
  assigned_at: string | null;
  completed_at: string | null;
  duration_s: number | null;
  task?: { id: string; status: string; cost_m: number; route: { to_pickup: XY[]; to_dropoff: XY[]; home: XY[] | null } };
}

export interface OrderDetail extends Order {
  tasks: { id: string; robot_id: string; status: string; cost_m: number; sends: number; assigned_at: string;
    acked_at: string | null; finished_at: string | null; fail_reason: string | null }[];
  timeline: { at: string; from: OrderStatus | null; to: OrderStatus; robot_id: string | null; detail: Record<string, unknown> }[];
  waiting_for: Record<string, string> | null;
}

export interface OrderStats {
  open: number;
  waiting: number;
  in_progress: number;
  completed_24h: number;
  avg_completion_s: number | null;
  by_status: Record<OrderStatus, number>;
}

export type LiveMessage =
  | { type: "snapshot"; robots: RobotState[]; user?: { username: string; role: string }; fleet?: FleetState | null }
  | { type: "robot_state"; robot: RobotState }
  | { type: "alert"; alert: Alert }
  | { type: "fleet_control"; fleet: FleetState }
  | { type: "event"; robot_id: string | null; event: string }
  | { type: "layout_published"; version: number }
  | { type: "config_ack"; robot_id: string; layout_version: number; ok: boolean; current: boolean }
  | { type: "robots_changed" }
  | { type: "robot_removed"; robot_id: string }
  | { type: "order_update"; order: Order };

export type LinkState = "connecting" | "live" | "reconnecting";
