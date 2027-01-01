import type { RobotStatus } from "./types";

export const STATUS_LABEL: Record<RobotStatus, string> = {
  idle: "Idle",
  moving: "Moving",
  working: "Working",
  charging: "Charging",
  error: "Error",
  paused: "Paused",
  offline: "Offline",
};

export const STATUS_COLOR: Record<RobotStatus, string> = {
  idle: "#94a3b8",
  moving: "#22d3ee",
  working: "#a78bfa",
  charging: "#4ade80",
  error: "#f87171",
  paused: "#fb923c",
  offline: "#475569",
};

export function batteryColor(pct: number): string {
  if (pct < 20) return "#f87171";
  if (pct < 30) return "#fbbf24";
  return "#4ade80";
}

/** Warning and return levels come from each robot's settings (setup screen); 30/20 % by default. */
export function batteryColorFor(pct: number, warn = 30, ret = 20): string {
  if (pct <= ret) return "#f87171";
  if (pct < warn) return "#fbbf24";
  return "#4ade80";
}

export const SEVERITY_COLOR = { info: "#60a5fa", warning: "#fbbf24", error: "#f87171" } as const;
