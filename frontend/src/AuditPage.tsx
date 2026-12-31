import { useEffect, useState } from "react";
import { api } from "./api";

interface Entry {
  id: number;
  actor: string;
  action: string;
  target: string;
  detail: Record<string, unknown>;
  created_at: string;
  hash: string;
}
interface Check {
  ok: boolean;
  rows: number;
  head?: string;
  first_bad_id?: number;
  reason?: string;
}

const FILTERS = [
  { id: "", label: "All" },
  { id: "auth.", label: "Logins" },
  { id: "wms.", label: "Refused WMS calls" },
  { id: "layout.", label: "Layouts" },
  { id: "robot.", label: "Robots" },
  { id: "order.", label: "Orders" },
  { id: "user.", label: "Users" },
];

/** Admin only: the audit log and a check of its hash chain. */
export function AuditPage({ tick }: { tick: number }) {
  const [rows, setRows] = useState<Entry[]>([]);
  const [check, setCheck] = useState<Check | null>(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const q = filter ? `&action=${encodeURIComponent(filter)}` : "";
    api.get<Entry[]>(`/api/audit?limit=200${q}`).then(setRows).catch((e) => setError(String(e.message ?? e)));
  }, [filter, tick]);

  const verify = () => api.get<Check>("/api/audit/verify").then(setCheck).catch((e) => setError(String(e.message ?? e)));
  useEffect(() => {
    void verify();
  }, [tick]);

  return (
    <main className="audit">
      <section className="panel">
        <h2>Audit log</h2>
        <p className="muted">
          Every row is chained to the one before it with SHA-256, and the database refuses to change or delete rows.
          Editing a row behind the application's back breaks the chain from that row on.
        </p>
        <div className="audit-bar">
          <span className={`chain ${check ? (check.ok ? "ok" : "bad") : ""}`}>
            {check
              ? check.ok
                ? `Chain intact · ${check.rows} rows · head ${check.head?.slice(0, 12)}…`
                : `Chain broken at row ${check.first_bad_id}: ${check.reason}`
              : "Checking…"}
          </span>
          <button className="btn" onClick={() => void verify()}>Check again</button>
          <span className="filters">
            {FILTERS.map((f) => (
              <button key={f.id} className={`tool ${filter === f.id ? "active" : ""}`} onClick={() => setFilter(f.id)}>
                {f.label}
              </button>
            ))}
          </span>
        </div>
        {error && <p className="login-error">{error}</p>}
        <table className="audit-table">
          <thead>
            <tr><th>#</th><th>When</th><th>Who</th><th>What</th><th>Target</th><th>Detail</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className={r.action.includes("refused") || r.action.includes("failed") || r.action.includes("reuse") ? "warn" : ""}>
                <td>{r.id}</td>
                <td>{new Date(r.created_at).toLocaleString()}</td>
                <td>{r.actor}</td>
                <td><code>{r.action}</code></td>
                <td>{r.target}</td>
                <td className="detail">{Object.entries(r.detail).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </main>
  );
}
