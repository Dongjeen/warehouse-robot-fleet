import { useEffect, useMemo, useState } from "react";
import { WarehouseMap } from "./components/WarehouseMap";
import { RobotList } from "./components/RobotList";
import { EventList } from "./components/EventList";
import type { FleetEvent, Layout, RobotState } from "./types";

interface Props {
  robots: Record<string, RobotState>;
  alertTick: number;
  layoutVersion: number | null;
  onLayout: (layout: Layout | null) => void;
}

export function Dashboard({ robots, alertTick, layoutVersion, onLayout }: Props) {
  const [layout, setLayout] = useState<Layout | null>(null);
  const [events, setEvents] = useState<FleetEvent[]>([]);
  const [selected, setSelected] = useState<string | null>(null);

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
  const online = list.filter((r) => r.status !== "offline");
  const kpis = [
    { label: "Online", value: `${online.length}/${layout?.robots.length ?? list.length}` },
    { label: "Moving", value: list.filter((r) => r.status === "moving").length },
    { label: "Charging", value: list.filter((r) => r.status === "charging").length },
    {
      label: "Avg battery",
      value: online.length ? `${Math.round(online.reduce((s, r) => s + r.battery_pct, 0) / online.length)}%` : "–",
    },
  ];

  return (
    <>
      <section className="kpis">
        {kpis.map((k) => (
          <div key={k.label} className="kpi">
            <span className="kpi-label">{k.label}</span>
            <span className="kpi-value">{k.value}</span>
          </div>
        ))}
      </section>

      <main className="body">
        <section className="panel map-panel">
          {layout ? (
            <WarehouseMap layout={layout} robots={list} selected={selected} onSelect={setSelected} />
          ) : (
            <p className="muted">No published layout yet. Is the backend running? Publish one on the Setup screen.</p>
          )}
          <div className="legend">
            <span><i className="sw rack" /> Rack</span>
            <span><i className="sw charger" /> Charger</span>
            <span><i className="sw dropoff" /> Drop-off</span>
            <span><i className="sw pickup" /> Pickup</span>
            <span><i className="sw nogo" /> No-go</span>
          </div>
        </section>
        <aside className="side">
          <section className="panel">
            <h2>Robots</h2>
            <RobotList robots={list} selected={selected} onSelect={setSelected} />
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
