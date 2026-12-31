import type { FleetEvent } from "../types";

const LABEL: Record<string, string> = {
  low_battery: "Low battery",
  offline: "Went offline",
  back_online: "Back online",
  task_at_pickup: "At the pickup point",
  task_picked: "Picked the item",
  task_completed: "Delivered",
  task_failed: "Task failed",
  cmd_ack_timeout: "Did not answer a command",
  order_requeued: "Order back in the queue",
  order_failed: "Order failed",
};

function describe(e: FleetEvent): string {
  const base = LABEL[e.type] ?? e.type.replaceAll("_", " ");
  if (e.type === "low_battery" && typeof e.payload.battery_pct === "number") return `${base} (${e.payload.battery_pct.toFixed(0)}%)`;
  if (e.type === "offline" && e.payload.reason === "no_telemetry") return `${base}: no telemetry`;
  const reason = typeof e.payload.reason === "string" ? e.payload.reason : null;
  const order = typeof e.payload.wms_order_id === "string" ? e.payload.wms_order_id : null;
  if (e.type === "task_failed" || e.type === "cmd_ack_timeout" || e.type.startsWith("order_")) {
    return [base, order, reason].filter(Boolean).join(" · ");
  }
  if (e.type.startsWith("task_") && typeof e.payload.task_id === "string") return `${base} (${e.payload.task_id})`;
  return base;
}

export function EventList({ events }: { events: FleetEvent[] }) {
  if (events.length === 0) return <p className="muted">No alerts yet.</p>;
  return (
    <ul className="event-list">
      {events.map((e) => (
        <li key={e.id} className={`event ${e.severity}`}>
          <span className="event-dot" />
          <span className="event-text">
            <strong>{e.robot_id ?? "system"}</strong> {describe(e)}
          </span>
          <time>{new Date(e.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
        </li>
      ))}
    </ul>
  );
}
