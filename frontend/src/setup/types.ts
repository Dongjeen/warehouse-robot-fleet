import type { Pt, Rect, ZoneType } from "../types";

export type Side = "north" | "south" | "east" | "west";

export interface SetupZone {
  id: number;
  key: string;
  type: ZoneType;
  name: string;
  rect: Rect | null;
  points: Pt[] | null;
  heading_deg: number;
  bays?: number;
  levels?: number;
  access_side?: Side;
  code_prefix?: string;
}

export interface SetupLayout {
  id: number;
  name: string;
  status: "draft" | "published" | "archived";
  version: number | null;
  based_on_version: number | null;
  width_m: number;
  height_m: number;
  grid_size_m: number;
  meters_per_px: number | null;
  map_image: { id: number; url: string; width_px?: number; height_px?: number } | null;
  updated_at: string | null;
  published_at: string | null;
  zones?: SetupZone[];
  slots?: { total: number; mapped: number };
}

export interface Slot {
  id: number;
  rack_key: string;
  rack_name: string;
  bay: number;
  level: number;
  access: Pt;
  code: string | null;
}

export interface Check {
  id: string;
  title: string;
  severity: "error" | "warning";
  ok: boolean;
  detail: string;
  items: string[];
  more: number;
}

export interface Validation {
  ok: boolean;
  checks: Check[];
}

export interface SetupRobot {
  id: string;
  model: string;
  max_speed_mps: number;
  payload_kg: number;
  battery_warn_pct: number;
  battery_return_pct: number;
  home_charger_key: string | null;
  credentials: string;
  credentials_issued_at: string | null;
  online: boolean;
  config: {
    state: "applied" | "pending" | "failed" | "no_layout";
    expected_layout_version: number | null;
    applied_layout_version: number | null;
    applied_at: string | null;
    error: string | null;
  };
}

export interface Credentials {
  username: string;
  password: string;
  broker: string;
  topic_prefix: string;
  simulator_command: string;
  note: string;
}

export type StepId = "map" | "zones" | "locations" | "robots" | "publish";
