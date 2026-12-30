import type { RobotStatus } from "./types";

export const STATUS_LABEL: Record<RobotStatus, string> = {
  idle: "Idle",
  moving: "Moving",
  working: "Working",
  charging: "Charging",
  error: "Error",
  offline: "Offline",
};

export const STATUS_COLOR: Record<RobotStatus, string> = {
  idle: "#94a3b8",
  moving: "#22d3ee",
  working: "#a78bfa",
  charging: "#4ade80",
  error: "#f87171",
  offline: "#475569",
};

export function batteryColor(pct: number): string {
  if (pct < 20) return "#f87171";
  if (pct < 30) return "#fbbf24";
  return "#4ade80";
}
