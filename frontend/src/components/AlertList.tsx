import { useEffect, useState } from "react";
import { api } from "../api";
import type { Alert } from "../types";

const KIND_LABEL: Record<string, string> = {
  battery_low: "Battery low",
  battery_critical: "Battery empty",
  no_response: "No response",
  robot_error: "Robot error",
  task_delayed: "Order late",
  charger_full: "Chargers full",
  cmd_ack_timeout: "Command not answered",
  order_failed: "Order failed",
  config_rejected: "Layout refused",
  line_down: "Line stopped",
  line_no_data: "No PLC data",
  line_rejects: "High rejects",
};

export function alertLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind.replaceAll("_", " ");
}

function since(iso: string): string {
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.round(s / 60)}m`;
  return `${Math.round(s / 3600)}h`;
}

interface Props {
  tick: number; // bumps on every alert change from the WebSocket
  canAck: boolean;
  robotId?: string; // only this robot's alerts
  lineId?: string; // only this packaging line's alerts
  initial?: Alert[];
}

/** Open alerts, most serious first. Condition alerts (battery, no response, late order) close by
 * themselves when the problem goes away; the others wait for an operator to acknowledge them. */
export function AlertList({ tick, canAck, robotId, lineId, initial }: Props) {
  const [alerts, setAlerts] = useState<Alert[]>(initial ?? []);
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const url = `/api/alerts?state=open${robotId ? `&robot_id=${encodeURIComponent(robotId)}` : ""}`
      + (lineId ? `&line_id=${encodeURIComponent(lineId)}` : "");
    const load = () => api.get<Alert[]>(url).then(setAlerts).catch(() => undefined);
    load();
    const id = window.setInterval(load, 10_000);
    return () => window.clearInterval(id);
  }, [tick, robotId, lineId]);

  const ack = async (a: Alert) => {
    setBusy(a.id);
    setError(null);
    try {
      const updated = await api.post<Alert>(`/api/alerts/${a.id}/ack`);
      setAlerts((prev) => (updated.resolved_at ? prev.filter((x) => x.id !== a.id) : prev.map((x) => (x.id === a.id ? updated : x))));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (alerts.length === 0) return <p className="muted">{lineId ? "No open alerts for this line." : "No open alerts. All robots are fine."}</p>;
  return (
    <>
      {error && <p className="error small">{error}</p>}
      <ul className="alert-list">
        {alerts.map((a) => (
          <li key={a.id} className={`alert ${a.severity} ${a.acked_at ? "acked" : ""}`}>
            <span className="alert-bar" />
            <div className="alert-body">
              <div className="alert-top">
                <strong>{alertLabel(a.kind)}</strong>
                {a.robot_id && !robotId && <a href={`#/robots/${encodeURIComponent(a.robot_id)}`} className="mono">{a.robot_id}</a>}
                {typeof a.detail.line_id === "string" && !lineId && (
                  <a href={`#/lines/${encodeURIComponent(a.detail.line_id)}`} className="mono">{a.detail.line_id}</a>
                )}
                <time title={new Date(a.opened_at).toLocaleString()}>{since(a.opened_at)}</time>
              </div>
              <p>{a.message}{typeof a.detail.count === "number" && a.detail.count > 1 ? ` (×${a.detail.count})` : ""}</p>
              {a.acked_at ? (
                <p className="muted small">Seen by {a.acked_by}{a.needs_ack ? "" : " · closes when fixed"}</p>
              ) : canAck ? (
                <button className="link-btn small" disabled={busy === a.id} onClick={() => void ack(a)}>
                  {a.needs_ack ? "Acknowledge" : "Mark as seen"}
                </button>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
