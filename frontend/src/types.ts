export type RobotStatus = "idle" | "moving" | "working" | "charging" | "error" | "offline";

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
}

export type ZoneType = "rack" | "charger" | "dropoff" | "pickup" | "no_go";

export interface Zone {
  id: string;
  type: ZoneType;
  name: string;
  rect: [number, number, number, number]; // x, y, width, height in meters
}

export interface Layout {
  version: number;
  name: string;
  width_m: number;
  height_m: number;
  grid_size_m: number;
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

export type LiveMessage =
  | { type: "snapshot"; robots: RobotState[] }
  | { type: "robot_state"; robot: RobotState }
  | { type: "alert"; robot_id: string; alert: string; severity: string; [k: string]: unknown };

export type LinkState = "connecting" | "live" | "reconnecting";
