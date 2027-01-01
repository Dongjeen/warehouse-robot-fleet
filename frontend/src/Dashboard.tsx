import { useEffect, useMemo, useState } from "react";
import { WarehouseMap } from "./components/WarehouseMap";
import { RobotList } from "./components/RobotList";
import { EventList } from "./components/EventList";
import { ActiveOrders } from "./components/ActiveOrders";
import { AlertList } from "./components/AlertList";
import { useActiveOrders, useOrderStats } from "./useOrders";
import { duration, routeColors } from "./orderStatus";
import { api } from "./api";
import type { FleetEvent, FleetState, Layout, Order, RobotState } from "./types";

interface Props {
  robots: Record<string, RobotState>;
  alertTick: number;
  layoutVersion: number | null;
  onLayout: (layout: Layout | null) => void;
  orderUpdates: Record<number, Order>;
  orderTick: number;
  fleet: FleetState | null;
  onFleet: (f: FleetState) => void;
  canOperate: boolean;
}

export function Dashboard({ robots, alertTick, layoutVersion, onLayout, orderUpdates, orderTick, fleet, onFleet,
  canOperate }: Props) {
  const [layout, setLayout] = useState<Layout | null>(null);
  const [events, setEvents] = useState<FleetEvent[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const orders = useActiveOrders(orderUpdates, orderTick);
  const stats = useOrderStats(orderTick);

  // reload the map whenever a new layout version is published on the setup screen
  useEffect(() => {
    api.get<Layout>("/api/layout")
      .then((l) => {
        setLayout(l);
        onLayout(l);
      })
      .catch(() => setLayout(null));
  }, [layoutVersion, onLayout]);

  useEffect(() => {
    const load = () =>
      api.get<FleetEvent[]>("/api/events?limit=30").then(setEvents).catch(() => undefined);
    load();
    const id = window.setInterval(load, 5000);
    return () => window.clearInterval(id);
  }, [alertTick]);

  const list = useMemo(() => Object.values(robots).sort((a, b) => a.robot_id.localeCompare(b.robot_id)), [robots]);
  const colors = useMemo(() => routeColors(list.map((r) => r.robot_id)), [list]);
  const byRobot = useMemo(
    () => Object.fromEntries(orders.filter((o) => o.robot_id && o.task).map((o) => [o.robot_id as string, o])),
    [orders],
  );
  const online = list.filter((r) => r.status !== "offline");
  const kpis = [
    { label: "Robots online", value: `${online.length}/${layout?.robots.length ?? list.length}` },
    { label: "Open orders", value: stats ? `${stats.open}` : "–", hint: stats ? `${stats.waiting} waiting` : "" },
    { label: "Done (24 h)", value: stats ? `${stats.completed_24h}` : "–" },
    { label: "Avg order time", value: duration(stats?.avg_completion_s ?? null) },
  ];

  return (
    <>
      <FleetBar fleet={fleet} onFleet={onFleet} canOperate={canOperate} />
      <section className="kpis">
        {kpis.map((k) => (
          <div key={k.label} className="kpi">
            <span className="kpi-label">{k.label}</span>
            <span className="kpi-value">{k.value}</span>
            {k.hint ? <span className="kpi-hint">{k.hint}</span> : null}
          </div>
        ))}
      </section>

      <main className="body">
        <section className="panel map-panel">
          {layout ? (
            <WarehouseMap layout={layout} robots={list} selected={selected} onSelect={setSelected}
              orders={orders} routeColors={colors} />
          ) : (
            <p className="muted">No published layout yet. Is the backend running? Publish one on the Setup screen.</p>
          )}
          <div className="legend">
            <span><i className="sw rack" /> Rack</span>
            <span><i className="sw charger" /> Charger</span>
            <span><i className="sw dropoff" /> Drop-off</span>
            <span><i className="sw nogo" /> No-go</span>
            <span><i className="sw pick" /> Pickup (WMS location)</span>
            <span><i className="sw route-ahead" /> To pickup</span>
            <span><i className="sw route-carry" /> To drop-off</span>
          </div>
        </section>
        <aside className="side">
          <section className="panel">
            <h2>Alerts</h2>
            <AlertList tick={alertTick} canAck={canOperate} />
          </section>
          <section className="panel">
            <h2>Open orders <a href="#/orders" className="panel-link">All orders →</a></h2>
            <ActiveOrders orders={orders} colors={colors} />
          </section>
          <section className="panel">
            <h2>Robots</h2>
            <RobotList robots={list} selected={selected} onSelect={setSelected} orders={byRobot} colors={colors} />
          </section>
          <section className="panel">
            <h2>Recent events</h2>
            <EventList events={events} />
          </section>
        </aside>
      </main>
    </>
  );
}

/** Fleet pause: every robot stops where it is and keeps its job; orders keep arriving and wait.
 * Two clicks to pause (the second confirms), one to resume. */
function FleetBar({ fleet, onFleet, canOperate }: { fleet: FleetState | null; onFleet: (f: FleetState) => void; canOperate: boolean }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!confirm) return;
    const id = window.setTimeout(() => setConfirm(false), 4000);
    return () => window.clearTimeout(id);
  }, [confirm]);

  const send = async (path: "pause" | "resume") => {
    setBusy(true);
    setError(null);
    try {
      onFleet(await api.post<FleetState>(`/api/fleet/${path}`, path === "pause" ? { reason: "paused on the dashboard" } : undefined));
      setConfirm(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const paused = fleet?.paused ?? false;
  const held = fleet ? Object.entries(fleet.robots).filter(([, r]) => r.mode === "maintenance" || r.paused) : [];
  if (!paused && !canOperate && held.length === 0) return null;
  return (
    <section className={`fleet-bar ${paused ? "paused" : ""}`}>
      <div>
        {paused ? (
          <strong>Fleet paused{fleet?.paused_by ? ` by ${fleet.paused_by}` : ""}
            {fleet?.paused_at ? ` at ${new Date(fleet.paused_at).toLocaleTimeString()}` : ""}.</strong>
        ) : (
          <strong>Fleet running.</strong>
        )}{" "}
        <span className="muted">
          {paused ? "Robots stand still and keep their orders; new orders wait." : "Robots take orders as they come."}
          {held.length > 0 && ` Held one by one: ${held.map(([id, r]) => `${id} (${r.mode === "maintenance" ? "maintenance" : "paused"})`).join(", ")}.`}
        </span>
        {error && <span className="error small"> {error}</span>}
      </div>
      {canOperate && (paused ? (
        <button className="btn primary" disabled={busy} onClick={() => void send("resume")}>Resume fleet</button>
      ) : confirm ? (
        <button className="btn danger" disabled={busy} onClick={() => void send("pause")}>Click again to pause every robot</button>
      ) : (
        <button className="btn" disabled={busy} onClick={() => setConfirm(true)}>Pause fleet</button>
      ))}
    </section>
  );
}
