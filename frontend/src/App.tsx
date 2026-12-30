import { useEffect, useMemo, useState } from "react";
import { WarehouseMap } from "./components/WarehouseMap";
import { RobotList } from "./components/RobotList";
import { EventList } from "./components/EventList";
import { useLiveFleet } from "./useLiveFleet";
import type { FleetEvent, Layout } from "./types";

const LINK_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting" } as const;

export default function App() {
  const { robots, link, alertTick } = useLiveFleet();
  const [layout, setLayout] = useState<Layout | null>(null);
  const [events, setEvents] = useState<FleetEvent[]>([]);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/layout").then((r) => r.json()).then(setLayout).catch(() => setLayout(null));
  }, []);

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
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <img src="/robot.svg" alt="" width={28} height={28} />
          <div>
            <h1>Fleet Control</h1>
            <p>{layout ? `${layout.name} · layout v${layout.version}` : "Loading layout…"}</p>
          </div>
        </div>
        <span className={`link ${link}`}>
          <span className="link-dot" /> {LINK_TEXT[link]}
        </span>
      </header>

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
            <p className="muted">Can't load the layout. Is the backend running?</p>
          )}
          <div className="legend">
            <span><i className="sw rack" /> Rack</span>
            <span><i className="sw charger" /> Charger</span>
            <span><i className="sw dropoff" /> Pack station</span>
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
    </div>
  );
}
