import { useEffect, useState } from "react";
import { api } from "../../api";
import type { StepProps } from "../SetupPage";
import type { SetupRobot, Validation } from "../types";

/** Step 5: run the checks; publish only when there is no error; then watch robots confirm. */
export function PublishStep({ layout, editable, reload, notify, setupTick }: StepProps & { setupTick: number }) {
  const [result, setResult] = useState<Validation | null>(null);
  const [robots, setRobots] = useState<SetupRobot[]>([]);
  const [busy, setBusy] = useState(false);

  const check = () => api.post<Validation>(`/api/setup/layouts/${layout.id}/validate`).then(setResult).catch((e) => notify(e.message, "error"));
  useEffect(() => { check(); }, [layout.id, layout.updated_at]);
  useEffect(() => {
    api.get<SetupRobot[]>("/api/setup/robots").then(setRobots).catch(() => undefined);
  }, [setupTick, layout.status]);

  const publish = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ version: number; robots_sent: string[] }>(`/api/setup/layouts/${layout.id}/publish`);
      notify(`Published v${r.version}. Sending it to ${r.robots_sent.length} robot(s)…`);
      await reload();
    } catch (e) {
      notify((e as Error).message, "error");
      check();
    } finally {
      setBusy(false);
    }
  };

  const errors = result?.checks.filter((c) => !c.ok && c.severity === "error").length ?? 0;
  const applied = robots.filter((r) => r.config.state === "applied").length;
  return (
    <div className="step">
      <h2>5 · Validate &amp; publish</h2>
      <ul className="checks">
        {result?.checks.map((c) => (
          <li key={c.id} className={c.ok ? "ok" : c.severity}>
            <span className="check-icon" aria-hidden>{c.ok ? "✓" : c.severity === "error" ? "✕" : "!"}</span>
            <div>
              <strong>{c.title}</strong>
              {c.detail && <small className="muted"> {c.detail}</small>}
              {!c.ok && c.items.length > 0 && (
                <ul>{c.items.map((i) => <li key={i}>{i}</li>)}{c.more > 0 && <li>…and {c.more} more</li>}</ul>
              )}
            </div>
          </li>
        ))}
      </ul>
      {editable ? (
        <div className="row">
          <button className="btn primary" disabled={!result?.ok || busy} onClick={publish}>
            Publish this draft
          </button>
          <button className="btn ghost" onClick={check}>Check again</button>
        </div>
      ) : (
        <p className="muted small">v{layout.version} is live. Start a draft (left) to make changes.</p>
      )}
      {editable && errors > 0 && <p className="small warn">Fix {errors} error{errors > 1 ? "s" : ""} to enable publishing.</p>}

      <h3>Robots on the latest version</h3>
      <div className="progress"><div style={{ width: `${robots.length ? (applied / robots.length) * 100 : 0}%` }} /></div>
      <ul className="rollout">
        {robots.map((r) => (
          <li key={r.id}>
            <strong>{r.id}</strong>
            <span className={`badge cfg ${r.config.state}`}>
              {r.config.state === "applied" ? `Applied v${r.config.applied_layout_version}` : r.config.state === "pending" ? (r.online ? "Waiting for ack" : "Waiting · offline") : r.config.state === "failed" ? "Refused" : "No layout"}
            </span>
          </li>
        ))}
      </ul>
      <p className="muted small">Configs are retained MQTT messages: a robot that is offline now gets the new version as soon as it connects.</p>
    </div>
  );
}
