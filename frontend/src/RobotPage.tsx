import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { AlertList } from "./components/AlertList";
import { BatteryChart } from "./components/BatteryChart";
import { EventList } from "./components/EventList";
import { ORDER_LABEL } from "./orderStatus";
import { STATUS_COLOR, STATUS_LABEL, batteryColorFor } from "./status";
import type { RobotDetail, RobotOps, RobotState } from "./types";

interface Props {
  robotId: string;
  live: RobotState | undefined; // latest state from the WebSocket
  alertTick: number;
  opsTick: number; // fleet or robot flags changed
  canOperate: boolean;
}

type Action = "pause" | "resume" | "charge" | "maintenance" | "maintenance/end";

/** One robot: state, current order, settings, battery over the last hour, alerts, events,
 * and the operator buttons (pause, send to charger, maintenance). Design doc "로봇 상세 화면". */
export function RobotPage({ robotId, live, alertTick, opsTick, canOperate }: Props) {
  const [d, setD] = useState<RobotDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [reason, setReason] = useState("");
  const [minutes, setMinutes] = useState(60);

  const load = useCallback(() => {
    api.get<RobotDetail>(`/api/robots/${encodeURIComponent(robotId)}/detail?minutes=${minutes}`)
      .then((x) => {
        setD(x);
        setError(null);
      })
      .catch((e) => setError((e as Error).message));
  }, [robotId, minutes]);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 5000);
    return () => window.clearInterval(id);
  }, [load, alertTick, opsTick]);

  const act = async (action: Action) => {
    setBusy(action);
    setError(null);
    try {
      const body = action === "pause" || action === "maintenance" ? { reason: reason.trim() || null } : undefined;
      await api.post<RobotOps>(`/api/robots/${encodeURIComponent(robotId)}/${action}`, body);
      setReason("");
      load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (!d) {
    return (
      <main className="robot-page">
        <p><a href="#/" className="back-link">← Live map</a></p>
        <p className={error ? "error" : "muted"}>{error ?? "Loading…"}</p>
      </main>
    );
  }

  const s = live ?? d.state;
  const ops = d.ops;
  const inMaintenance = ops.mode === "maintenance";
  const status = s?.status ?? "offline";
  const r = d.robot;

  return (
    <main className="robot-page">
      <p><a href="#/" className="back-link">← Live map</a></p>
      <section className="panel robot-head">
        <div>
          <h2 className="robot-title">
            {r.id}
            <span className="status-pill" style={{ color: STATUS_COLOR[status], borderColor: STATUS_COLOR[status] }}>
              {STATUS_LABEL[status]}
            </span>
            {inMaintenance && <span className="badge maint">Maintenance</span>}
            {ops.paused && <span className="badge paused">Paused by operator</span>}
            {!ops.paused && d.fleet_paused && <span className="badge paused">Fleet paused</span>}
          </h2>
          <p className="muted">
            {r.model} · up to {r.max_speed_mps} m/s · {r.payload_kg} kg · home charger {r.home_charger ?? "–"}
          </p>
          {inMaintenance && (
            <p className="small warn">
              In maintenance since {ops.mode_changed_at ? new Date(ops.mode_changed_at).toLocaleString() : "?"}
              {ops.mode_changed_by ? ` (${ops.mode_changed_by})` : ""}{ops.mode_reason ? `: ${ops.mode_reason}` : ""}. It gets no orders.
            </p>
          )}
          {ops.busy_reason && !inMaintenance && <p className="small muted">Not taking orders: {ops.busy_reason}.</p>}
        </div>
        {canOperate && (
          <div className="robot-actions">
            <input className="reason" placeholder="Reason (optional)" maxLength={120} value={reason}
              onChange={(e) => setReason(e.target.value)} />
            <div className="row wrap">
              {ops.paused ? (
                <button className="btn" disabled={!!busy} onClick={() => void act("resume")}>Resume</button>
              ) : (
                <button className="btn" disabled={!!busy || inMaintenance} onClick={() => void act("pause")}>Pause</button>
              )}
              <button className="btn" disabled={!!busy || inMaintenance || ops.held || !!d.task || ops.trip?.purpose === "charge"}
                title={d.task ? "Working on an order: it drives to its charger when the order is done" : undefined}
                onClick={() => void act("charge")}>Send to charger</button>
              {inMaintenance ? (
                <button className="btn primary" disabled={!!busy} onClick={() => void act("maintenance/end")}>End maintenance</button>
              ) : (
                <button className="btn danger" disabled={!!busy} onClick={() => void act("maintenance")}>Maintenance mode</button>
              )}
            </div>
            <p className="muted small">
              Maintenance: the robot stops and gets no orders; an order it hasn't picked up yet goes back in the queue.
            </p>
          </div>
        )}
      </section>
      {error && <p className="error">{error}</p>}

      <div className="robot-grid">
        <section className="panel">
          <h2>Now</h2>
          <dl className="facts">
            <div><dt>Battery</dt><dd style={{ color: batteryColorFor(s?.battery_pct ?? 0, r.battery_warn_pct, r.battery_return_pct) }}>
              {s ? `${s.battery_pct.toFixed(0)}%` : "–"}</dd></div>
            <div><dt>Position</dt><dd>{s ? `${s.x.toFixed(1)}, ${s.y.toFixed(1)} m` : "–"}</dd></div>
            <div><dt>Speed</dt><dd>{s ? `${s.speed_mps.toFixed(1)} m/s` : "–"}</dd></div>
            <div><dt>Last seen</dt><dd>{s ? new Date(s.last_seen_at).toLocaleTimeString() : "never"}</dd></div>
            <div><dt>Levels</dt><dd>warning {r.battery_warn_pct}% · return {r.battery_return_pct}%</dd></div>
            <div><dt>Layout</dt><dd>
              {r.applied_layout_version ? `v${r.applied_layout_version}` : "none"}
              {r.config_error ? <span className="badge cfg failed">refused</span>
                : r.config_current ? <span className="badge cfg applied">current</span>
                  : <span className="badge cfg pending">waiting for v{r.published_layout_version}</span>}
            </dd></div>
            <div><dt>Last {d.tasks_done.minutes} min</dt><dd>{d.tasks_done.done} done · {d.tasks_done.failed} failed</dd></div>
            {ops.trip && <div><dt>Driving</dt><dd>{ops.trip.purpose === "charge" ? `to charger ${ops.trip.spot}` : "to a waiting point"}</dd></div>}
          </dl>
          <h2>Current order</h2>
          {d.task ? (
            <p className="robot-job">
              <a href={`#/orders/${d.task.order_id}`}>{d.task.wms_order_id}</a> · {ORDER_LABEL[d.task.order_status]}{" "}
              <span className="mono">{d.task.location_code}</span> → {d.task.dropoff}
              <span className="muted"> · {d.task.cost_m} m{d.task.paused_s > 0 ? ` · paused ${Math.round(d.task.paused_s)} s` : ""}</span>
            </p>
          ) : <p className="muted">No order.</p>}
        </section>

        <section className="panel">
          <h2>Battery
            <select className="panel-select" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              <option value={15}>last 15 min</option>
              <option value={60}>last hour</option>
              <option value={240}>last 4 hours</option>
            </select>
          </h2>
          <BatteryChart points={d.battery} warn={r.battery_warn_pct} ret={r.battery_return_pct} minutes={d.tasks_done.minutes} />
        </section>

        <section className="panel">
          <h2>Open alerts</h2>
          <AlertList tick={alertTick + opsTick} canAck={canOperate} robotId={r.id} />
        </section>

        <section className="panel">
          <h2>Last 50 events</h2>
          <EventList events={d.events} />
        </section>
      </div>
    </main>
  );
}
