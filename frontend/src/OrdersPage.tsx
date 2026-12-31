import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "./api";
import { useOrders, useOrderStats } from "./useOrders";
import { ACTIVE, ORDER_COLOR, ORDER_LABEL, duration, since } from "./orderStatus";
import type { Order, OrderDetail, OrderStatus } from "./types";

interface Props {
  orderUpdates: Record<number, Order>;
  orderTick: number;
  selectedId: number | null;
  canEdit: boolean; // operator or admin; a viewer only looks
}

type Filter = "all" | "open" | "completed" | "problems";
const FILTERS: { id: Filter; label: string; test: (s: OrderStatus) => boolean }[] = [
  { id: "all", label: "All", test: () => true },
  { id: "open", label: "Open", test: (s) => ACTIVE.includes(s) },
  { id: "completed", label: "Completed", test: (s) => s === "completed" },
  { id: "problems", label: "Failed / cancelled", test: (s) => s === "failed" || s === "cancelled" },
];

function Pill({ status }: { status: OrderStatus }) {
  return (
    <span className="order-pill" style={{ color: ORDER_COLOR[status], borderColor: ORDER_COLOR[status] }}>
      {ORDER_LABEL[status]}
    </span>
  );
}

/** Orders screen: every order from the WMS (or made here), its robot and its timeline. */
export function OrdersPage({ orderUpdates, orderTick, selectedId, canEdit }: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const [refresh, setRefresh] = useState(0);
  const orders = useOrders(orderUpdates, orderTick, "limit=300", refresh);
  const stats = useOrderStats(orderTick);
  const shown = useMemo(() => orders.filter((o) => FILTERS.find((f) => f.id === filter)!.test(o.status)), [orders, filter]);
  const [toast, setToast] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 4000);
    return () => window.clearTimeout(id);
  }, [toast]);

  const random = async (count: number) => {
    if (!canEdit) return;
    try {
      await api.post(`/api/orders/random?count=${count}`);
      setToast(`${count} orders sent`);
      setRefresh((r) => r + 1);
    } catch (e) {
      setToast(e instanceof ApiError ? e.message : String(e));
    }
  };

  return (
    <main className="orders">
      <section className="panel">
        <div className="orders-bar">
          <div className="toolbar">
            {FILTERS.map((f) => (
              <button key={f.id} className={`tool ${filter === f.id ? "active" : ""}`} onClick={() => setFilter(f.id)}>
                {f.label}
              </button>
            ))}
          </div>
          {stats && (
            <span className="muted small">
              {stats.waiting} waiting · {stats.in_progress} in progress · {stats.completed_24h} done in 24 h · avg {duration(stats.avg_completion_s)}
            </span>
          )}
        </div>
        {canEdit ? (
          <NewOrder onDone={(msg) => { setToast(msg); setRefresh((r) => r + 1); }} onRandom={random} />
        ) : (
          <p className="muted">You are logged in as a viewer: you can follow orders, an operator creates and cancels them.</p>
        )}
        {shown.length === 0 ? (
          <p className="muted empty">No orders here yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="order-table">
              <thead>
                <tr><th>Order</th><th>Location</th><th>Drop-off</th><th>Prio</th><th>Status</th><th>Robot</th><th>Tries</th><th>Time</th></tr>
              </thead>
              <tbody>
                {shown.slice(0, 200).map((o) => (
                  <tr key={o.id} className={o.id === selectedId ? "selected" : ""} onClick={() => (location.hash = `#/orders/${o.id}`)}>
                    <td className="mono">{o.wms_order_id}</td>
                    <td className="mono">{o.location_code}</td>
                    <td>{o.dropoff}</td>
                    <td>{o.priority}</td>
                    <td><Pill status={o.status} /></td>
                    <td>{o.robot_id ?? "–"}</td>
                    <td>{o.attempts ? o.attempts + 1 : 1}</td>
                    <td className="num">{o.duration_s !== null ? duration(o.duration_s) : since(o.created_at, now)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <aside className="panel order-detail">
        {selectedId ? <Detail id={selectedId} tick={orderUpdates[selectedId]} onToast={setToast} canEdit={canEdit} /> : (
          <p className="muted">Pick an order to see which robot got it, why, and every step it went through.</p>
        )}
      </aside>
      {toast && <div className="toast">{toast}</div>}
    </main>
  );
}

function NewOrder({ onDone, onRandom }: { onDone: (msg: string) => void; onRandom: (n: number) => void }) {
  const [locs, setLocs] = useState<{ locations: string[]; dropoffs: string[] } | null>(null);
  const [code, setCode] = useState("");
  const [dropoff, setDropoff] = useState("");
  const [priority, setPriority] = useState(5);
  useEffect(() => {
    api.get<{ locations: string[]; dropoffs: string[] }>("/api/orders/locations").then((l) => {
      setLocs(l);
      setCode(l.locations[0] ?? "");
    }).catch(() => setLocs(null));
  }, []);
  if (!locs) return null;
  const submit = async () => {
    try {
      const o = await api.post<Order>("/api/orders", { location_code: code, priority, dropoff: dropoff || null });
      onDone(`Order ${o.wms_order_id} for ${o.location_code} created`);
    } catch (e) {
      onDone(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <div className="new-order">
      <label className="field inline">Location
        <select value={code} onChange={(e) => setCode(e.target.value)}>
          {locs.locations.map((c) => <option key={c}>{c}</option>)}
        </select>
      </label>
      <label className="field inline">Drop-off
        <select value={dropoff} onChange={(e) => setDropoff(e.target.value)}>
          <option value="">nearest</option>
          {locs.dropoffs.map((d) => <option key={d}>{d}</option>)}
        </select>
      </label>
      <label className="field inline">Priority
        <select value={priority} onChange={(e) => setPriority(Number(e.target.value))}>
          {[1, 3, 5, 7, 9].map((p) => <option key={p} value={p}>{p}{p === 9 ? " (urgent)" : ""}</option>)}
        </select>
      </label>
      <button className="btn primary" onClick={submit} disabled={!code}>Create order</button>
      <button className="btn" onClick={() => onRandom(10)}>10 random orders</button>
    </div>
  );
}

function Detail({ id, tick, onToast, canEdit }: { id: number; tick: Order | undefined; onToast: (m: string) => void; canEdit: boolean }) {
  const [d, setD] = useState<OrderDetail | null>(null);
  const [missing, setMissing] = useState(false);
  useEffect(() => {
    api.get<OrderDetail>(`/api/orders/${id}`).then((x) => { setD(x); setMissing(false); }).catch(() => setMissing(true));
  }, [id, tick]);
  if (missing) return <p className="muted">Order {id} not found.</p>;
  if (!d) return <p className="muted">Loading…</p>;
  const cancel = async () => {
    try {
      await api.post(`/api/orders/${id}/cancel`);
      onToast(`Order ${d.wms_order_id} cancelled`);
    } catch (e) {
      onToast(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <>
      <div className="zone-form-head">
        <h2 className="mono">{d.wms_order_id}</h2>
        <Pill status={d.status} />
      </div>
      <dl className="cred">
        <dt>Location</dt><dd><span className="mono">{d.location_code}</span> · rack {d.rack}, bay {d.bay}, level {d.level}</dd>
        <dt>Drop-off</dt><dd>{d.dropoff}</dd>
        <dt>Priority</dt><dd>{d.priority} · from {d.source === "ui" ? "this screen" : "the WMS"}</dd>
        <dt>Robot</dt><dd>{d.robot_id ?? "not assigned yet"}{d.task ? ` · route ${d.task.cost_m} m` : ""}</dd>
        {d.fail_reason && <><dt>Last problem</dt><dd className="warn">{d.fail_reason}</dd></>}
      </dl>
      {d.waiting_for && Object.keys(d.waiting_for).length > 0 && (
        <div className="callout small">
          <strong>Why it is still waiting</strong>
          <ul className="plain">
            {Object.entries(d.waiting_for).map(([rid, why]) => <li key={rid}><span className="mono">{rid}</span>: {why}</li>)}
          </ul>
        </div>
      )}
      <h3 className="sub">Timeline</h3>
      <ol className="timeline">
        {d.timeline.map((t, i) => (
          <li key={i}>
            <span className="dot" style={{ background: ORDER_COLOR[t.to] }} />
            <time>{new Date(t.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
            <span>
              <strong>{ORDER_LABEL[t.to]}</strong>
              {t.robot_id ? ` · ${t.robot_id}` : ""}
              {typeof t.detail.cost_m === "number" ? ` · ${t.detail.cost_m} m route` : ""}
              {typeof t.detail.reason === "string" ? ` · ${t.detail.reason}` : ""}
            </span>
          </li>
        ))}
      </ol>
      {d.tasks.length > 0 && (
        <>
          <h3 className="sub">Robot tasks</h3>
          <table className="robot-table">
            <thead><tr><th>Task</th><th>Robot</th><th>Status</th><th>Sent</th><th>Route</th></tr></thead>
            <tbody>
              {d.tasks.map((t) => (
                <tr key={t.id} title={t.fail_reason ?? ""}>
                  <td className="mono">{t.id}</td><td>{t.robot_id}</td><td>{t.status.replace("_", " ")}</td>
                  <td>{t.sends}×</td><td>{t.cost_m} m</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {canEdit && ACTIVE.includes(d.status) && <button className="btn danger" onClick={cancel}>Cancel order</button>}
    </>
  );
}
