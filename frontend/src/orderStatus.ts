import type { OrderStatus } from "./types";

export const ORDER_LABEL: Record<OrderStatus, string> = {
  received: "Received",
  assigned: "Assigned",
  picking: "Picking",
  delivering: "Delivering",
  completed: "Completed",
  requeued: "Re-queued",
  failed: "Failed",
  cancelled: "Cancelled",
};

export const ORDER_COLOR: Record<OrderStatus, string> = {
  received: "#94a3b8",
  assigned: "#22d3ee",
  picking: "#a78bfa",
  delivering: "#60a5fa",
  completed: "#4ade80",
  requeued: "#fbbf24",
  failed: "#f87171",
  cancelled: "#64748b",
};

export const ACTIVE: OrderStatus[] = ["received", "requeued", "assigned", "picking", "delivering"];

export function duration(s: number | null): string {
  if (s === null) return "–";
  if (s < 60) return `${Math.round(s)} s`;
  return `${Math.floor(s / 60)} m ${String(Math.round(s % 60)).padStart(2, "0")} s`;
}

export function since(iso: string, now = Date.now()): string {
  return duration(Math.max(0, (now - new Date(iso).getTime()) / 1000));
}

/** One colour per robot (in id order), so a robot's route and its label match on the map. */
const ROUTE_COLORS = ["#22d3ee", "#f472b6", "#facc15", "#a3e635", "#fb923c", "#c084fc", "#2dd4bf", "#f87171"];
export function routeColors(robotIds: string[]): Record<string, string> {
  return Object.fromEntries([...robotIds].sort().map((id, i) => [id, ROUTE_COLORS[i % ROUTE_COLORS.length]]));
}
