import { useEffect, useState } from "react";
import { api } from "../../api";
import type { StepProps } from "../SetupPage";
import type { Credentials, SetupRobot } from "../types";

const STATE_TEXT = { applied: "Applied", pending: "Waiting", failed: "Refused", no_layout: "No layout" } as const;

const EMPTY = { id: "", model: "SIM-AMR-100", max_speed_mps: "1.2", payload_kg: "100", battery_warn_pct: "30", battery_return_pct: "20", home_charger_key: "" };

/** Step 4: robot registry. A new robot gets its own MQTT password, shown once. */
export function RobotsStep({ layout, notify, setupTick }: StepProps & { setupTick: number }) {
  const [robots, setRobots] = useState<SetupRobot[]>([]);
  const [form, setForm] = useState<typeof EMPTY | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [creds, setCreds] = useState<Credentials | null>(null);
  const chargers = (layout.zones ?? []).filter((z) => z.type === "charger");

  const load = () => api.get<SetupRobot[]>("/api/setup/robots").then(setRobots).catch((e) => notify(e.message, "error"));
  useEffect(() => {
    load();
    const id = window.setInterval(load, 4000); // online flags change without a websocket event
    return () => window.clearInterval(id);
  }, [setupTick]);

  const body = (f: typeof EMPTY) => ({
    model: f.model, max_speed_mps: Number(f.max_speed_mps), payload_kg: Number(f.payload_kg),
    battery_warn_pct: Number(f.battery_warn_pct), battery_return_pct: Number(f.battery_return_pct),
    home_charger_key: f.home_charger_key || null,
  });

  const submit = async () => {
    if (!form) return;
    try {
      if (editing) {
        await api.patch(`/api/setup/robots/${editing}`, body(form));
        notify(`${editing} updated; its config is re-sent`);
      } else {
        const r = await api.post<{ credentials: Credentials }>("/api/setup/robots", { id: form.id.trim(), ...body(form) });
        setCreds(r.credentials);
      }
      setForm(null);
      setEditing(null);
      load();
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };

  const reissue = async (id: string) => {
    if (!window.confirm(`Make a new password for ${id}? The old one stops working for new connections.`)) return;
    const r = await api.post<{ credentials: Credentials }>(`/api/setup/robots/${id}/credentials`);
    setCreds(r.credentials);
    load();
  };

  const remove = async (id: string) => {
    if (!window.confirm(`Remove ${id} from the fleet? Its broker account and config are removed too.`)) return;
    await api.del(`/api/setup/robots/${id}`);
    notify(`${id} removed`);
    load();
  };

  const edit = (r: SetupRobot) => {
    setEditing(r.id);
    setForm({ id: r.id, model: r.model, max_speed_mps: String(r.max_speed_mps), payload_kg: String(r.payload_kg),
      battery_warn_pct: String(r.battery_warn_pct), battery_return_pct: String(r.battery_return_pct), home_charger_key: r.home_charger_key ?? "" });
  };

  const set = (k: keyof typeof EMPTY) => (e: { target: { value: string } }) => form && setForm({ ...form, [k]: e.target.value });

  return (
    <div className="step">
      <h2>4 · Robots</h2>
      <p className="muted small">Robots get their settings from the published layout. Changing a robot re-sends its config right away.</p>
      <table className="robot-table">
        <thead><tr><th>Robot</th><th>Speed</th><th>Home</th><th>Config</th><th /></tr></thead>
        <tbody>
          {robots.map((r) => (
            <tr key={r.id}>
              <td><span className={`dot ${r.online ? "on" : "off"}`} title={r.online ? "online" : "offline"} /> <strong>{r.id}</strong><br /><small className="muted">{r.credentials}</small></td>
              <td className="nowrap">{r.max_speed_mps} m/s</td>
              <td>{r.home_charger_key ?? <span className="muted">first</span>}</td>
              <td><span className={`badge cfg ${r.config.state}`}>{STATE_TEXT[r.config.state]}</span>
                {r.config.applied_layout_version && <small className="muted"> v{r.config.applied_layout_version}</small>}</td>
              <td className="actions">
                <button className="link-btn" onClick={() => edit(r)}>Edit</button>
                <button className="link-btn" onClick={() => reissue(r.id)}>New password</button>
                <button className="link-btn danger" onClick={() => remove(r.id)}>Remove</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!form && <button className="btn primary" onClick={() => { setEditing(null); setForm({ ...EMPTY, id: nextId(robots), home_charger_key: chargers[0]?.key ?? "" }); }}>Register a robot</button>}

      {form && (
        <form className="robot-form" onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <h3>{editing ? `Edit ${editing}` : "New robot"}</h3>
          <div className="grid2">
            <label className="field"><span>Robot id (MQTT username)</span><input value={form.id} disabled={!!editing} onChange={set("id")} pattern="[A-Za-z0-9_\-]{1,32}" required /></label>
            <label className="field"><span>Model</span><input value={form.model} onChange={set("model")} maxLength={64} /></label>
            <label className="field"><span>Max speed (m/s)</span><input type="number" step={0.1} min={0.1} max={5} value={form.max_speed_mps} onChange={set("max_speed_mps")} required /></label>
            <label className="field"><span>Payload (kg)</span><input type="number" min={0} value={form.payload_kg} onChange={set("payload_kg")} /></label>
            <label className="field"><span>Battery warning (%)</span><input type="number" min={1} max={99} value={form.battery_warn_pct} onChange={set("battery_warn_pct")} /></label>
            <label className="field"><span>Return to charger (%)</span><input type="number" min={1} max={99} value={form.battery_return_pct} onChange={set("battery_return_pct")} /></label>
          </div>
          <label className="field"><span>Home charger</span>
            <select value={form.home_charger_key} onChange={set("home_charger_key")}>
              <option value="">First charger</option>
              {chargers.map((c) => <option key={c.id} value={c.key}>{c.key} · {c.name}</option>)}
            </select>
          </label>
          <div className="row">
            <button className="btn primary" type="submit">{editing ? "Save" : "Register"}</button>
            <button className="btn ghost" type="button" onClick={() => { setForm(null); setEditing(null); }}>Cancel</button>
          </div>
        </form>
      )}

      {creds && <CredentialsDialog creds={creds} onClose={() => setCreds(null)} />}
    </div>
  );
}

function nextId(robots: SetupRobot[]): string {
  const n = Math.max(0, ...robots.map((r) => Number(r.id.match(/(\d+)$/)?.[1] ?? 0))) + 1;
  return `AMR-${String(n).padStart(2, "0")}`;
}

function CredentialsDialog({ creds, onClose }: { creds: Credentials; onClose: () => void }) {
  const [copied, setCopied] = useState<string | null>(null);
  const copy = (label: string, text: string) => navigator.clipboard?.writeText(text).then(() => setCopied(label));
  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="cred-title">
      <div className="modal">
        <h2 id="cred-title">MQTT login for {creds.username}</h2>
        <p className="warn small">{creds.note} Copy it now.</p>
        <dl className="cred">
          <dt>Username</dt><dd><code>{creds.username}</code></dd>
          <dt>Password</dt><dd><code>{creds.password}</code> <button className="link-btn" onClick={() => copy("password", creds.password)}>{copied === "password" ? "Copied" : "Copy"}</button></dd>
          <dt>Broker</dt><dd className="small">{creds.broker}</dd>
          <dt>Topics</dt><dd><code>{creds.topic_prefix}…</code></dd>
        </dl>
        <p className="small">Start a virtual robot with this login (run in the project folder):</p>
        <pre className="cmd">{creds.simulator_command}</pre>
        <div className="row">
          <button className="btn" onClick={() => copy("cmd", creds.simulator_command)}>{copied === "cmd" ? "Copied" : "Copy command"}</button>
          <button className="btn primary" onClick={onClose}>Done</button>
        </div>
      </div>
    </div>
  );
}
