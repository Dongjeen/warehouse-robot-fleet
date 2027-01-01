import type { FleetEvent } from "../types";

const LABEL: Record<string, string> = {
  low_battery: "Low battery",
  battery_low: "Battery below the warning level",
  battery_critical: "Battery at the return level",
  no_response: "No response for 30 s",
  robot_error: "Reports an error",
  task_delayed: "Order taking longer than expected",
  charger_full: "Every charger taken",
  config_rejected: "Refused the layout",
  order_released: "Gave its order back",
  sent_to_charger: "Sent to a charger",
  waiting_for_charger: "Waiting for a free charger",
  trip_arrived: "Arrived",
  fleet_paused: "Fleet paused",
  fleet_resumed: "Fleet resumed",
  robot_pause: "Paused by an operator",
  robot_resume: "Resumed",
  robot_maintenance_on: "Maintenance mode on",
  robot_maintenance_off: "Maintenance mode off",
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
  if ((e.type === "battery_low" || e.type === "battery_critical" || e.type === "sent_to_charger") && typeof e.payload.battery_pct === "number") {
    return `${base} (${Math.floor(e.payload.battery_pct)}%)`;
  }
  if (e.type.startsWith("robot_") || e.type.startsWith("fleet_")) {
    const who = typeof e.payload.by === "string" ? e.payload.by : null;
    const why = typeof e.payload.reason === "string" && e.payload.reason ? e.payload.reason : null;
    return [base, who && `by ${who}`, why].filter(Boolean).join(" · ");
  }
  if (e.type === "trip_arrived") return e.payload.purpose === "charge" ? "Arrived at the charger" : "Arrived at the waiting point";
  const reason = typeof e.payload.reason === "string" ? e.payload.reason : null;
  const order = typeof e.payload.wms_order_id === "string" ? e.payload.wms_order_id : null;
  if (e.type === "task_failed" || e.type === "cmd_ack_timeout" || e.type.startsWith("order_") || e.type === "task_delayed") {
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
