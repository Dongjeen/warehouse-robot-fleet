import { useEffect, useMemo, useState } from "react";
import { WarehouseMap } from "./components/WarehouseMap";
import { RobotList } from "./components/RobotList";
import { EventList } from "./components/EventList";
import { ActiveOrders } from "./components/ActiveOrders";
import { useActiveOrders, useOrderStats } from "./useOrders";
import { duration, routeColors } from "./orderStatus";
import type { FleetEvent, Layout, Order, RobotState } from "./types";

interface Props {
  robots: Record<string, RobotState>;
  alertTick: number;
  layoutVersion: number | null;
  onLayout: (layout: Layout | null) => void;
  orderUpdates: Record<number, Order>;
  orderTick: number;
}

export function Dashboard({ robots, alertTick, layoutVersion, onLayout, orderUpdates, orderTick }: Props) {
  const [layout, setLayout] = useState<Layout | null>(null);
  const [events, setEvents] = useState<FleetEvent[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const orders = useActiveOrders(orderUpdates, orderTick);
  const stats = useOrderStats(orderTick);

  // reload the map whenever a new layout version is published on the setup screen
  useEffect(() => {
    fetch("/api/layout")
      .then((r) => (r.ok ? r.json() : null))
      .then((l) => {
        setLayout(l);
        onLayout(l);
      })
      .catch(() => setLayout(null));
  }, [layoutVersion, onLayout]);

  useEffect(() => {
    const load = () =>
      fetch("/api/events?limit=30").then((r) => r.json()).then(setEvents).catch(() => undefined);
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
            <h2>Open orders <a href="#/orders" className="panel-link">All orders →</a></h2>
            <ActiveOrders orders={orders} colors={colors} />
          </section>
          <section className="panel">
            <h2>Robots</h2>
            <RobotList robots={list} selected={selected} onSelect={setSelected} orders={byRobot} colors={colors} />
          </section>
          <section className="panel">
            <h2>Alerts &amp; events</h2>
            <EventList events={events} />
          </section>
        </aside>
      </main>
    </>
  );
}
