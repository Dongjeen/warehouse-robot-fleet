import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { AlertList } from "../components/AlertList";
import {
  DefectBars, FactorBars, GROUP_COLOR, GROUP_LABEL, LossBar, OeeRing, OutputChart, Pareto, StateTimeline,
  clock, duration, groupOf,
} from "./charts";
import type { Category, LineDetail, LineLive, LineSummary, LinesResponse, Reason, Stop, Window } from "./types";

const WINDOWS: [Window, string][] = [["shift", "This shift"], ["1h", "1 h"], ["8h", "8 h"], ["24h", "24 h"]];
const CAT_LABEL: Record<Category, string> = { running: "Running", down: "Stopped", planned: "Planned stop", no_data: "No data" };

interface Props {
  selected: string | null; // line id from #/lines/PKG-L1
  alertTick: number;
  canOperate: boolean;
  isAdmin: boolean;
}

function stateColor(l: LineLive, reasons: Map<number, Reason>): string {
  if (l.category === "running") return GROUP_COLOR.running;
  if (l.category === "no_data") return GROUP_COLOR.no_data;
  return GROUP_COLOR[groupOf({ category: l.category, reason_code: l.reason_code ?? 900 }, reasons)];
}

function since(iso?: string | null): string {
  if (!iso) return "";
  return duration(Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000));
}

/** Packaging lines (phase 8): OEE per line from virtual PLC signals, stop timeline, Pareto of
 * stop reasons, rejects by cause, and stop reasons for operators to fill in. Read only towards
 * the machines: nothing here sends anything to a line. */
export function LinesPage({ selected, alertTick, canOperate, isAdmin }: Props) {
  const [win, setWin] = useState<Window>("shift");
  const [summary, setSummary] = useState<LinesResponse | null>(null);
  const [detail, setDetail] = useState<LineDetail | null>(null);
  const [reasons, setReasons] = useState<Map<number, Reason>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const current = selected ?? summary?.lines[0]?.line.line_id ?? null;

  useEffect(() => {
    api.get<Reason[]>("/api/lines/reasons").then((rs) => setReasons(new Map(rs.map((r) => [r.code, r])))).catch(() => undefined);
  }, []);

  const loadSummary = useCallback(() => {
    api.get<LinesResponse>(`/api/lines?window=${win}`).then((s) => { setSummary(s); setError(null); })
      .catch((e) => setError((e as Error).message));
  }, [win]);

  const loadDetail = useCallback(() => {
    if (!current) return;
    api.get<LineDetail>(`/api/lines/${encodeURIComponent(current)}?window=${win}`).then(setDetail)
      .catch((e) => setError((e as Error).message));
  }, [current, win]);

  useEffect(() => {
    loadSummary();
    const id = window.setInterval(loadSummary, 3000);
    return () => window.clearInterval(id);
  }, [loadSummary]);

  useEffect(() => {
    loadDetail();
    const id = window.setInterval(loadDetail, 5000);
    return () => window.clearInterval(id);
  }, [loadDetail]);

  const tz = summary?.plant_tz ?? "UTC";

  return (
    <main className="lines-page">
      <div className="lines-bar">
        <div>
          <h2 className="page-title">Packaging lines</h2>
          <p className="muted small">
            OEE from the lines' PLC signals (PackML tags over MQTT). Read only: the dashboard never sends anything to a machine.
            {summary && ` Times in ${tz}.`}
          </p>
        </div>
        <div className="seg" role="tablist" aria-label="Time window">
          {WINDOWS.map(([w, label]) => (
            <button key={w} role="tab" aria-selected={win === w} className={win === w ? "active" : ""} onClick={() => setWin(w)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="line-cards">
        {summary?.lines.map((s) => (
          <LineCard key={s.line.line_id} s={s} reasons={reasons} active={s.line.line_id === current} />
        ))}
        {!summary && <p className="muted">Loading…</p>}
      </div>

      {detail && detail.line.line_id === current && (
        <Detail d={detail} reasons={reasons} tz={tz} alertTick={alertTick} canOperate={canOperate} isAdmin={isAdmin}
          onChanged={() => { loadDetail(); loadSummary(); }} />
      )}
    </main>
  );
}

function LineCard({ s, reasons, active }: { s: LineSummary; reasons: Map<number, Reason>; active: boolean }) {
  const l = s.line;
  const color = stateColor(l, reasons);
  const speedPct = l.rated_speed_ppm ? Math.min(100, (100 * (l.cur_speed_ppm ?? 0)) / l.rated_speed_ppm) : 0;
  return (
    <a href={`#/lines/${encodeURIComponent(l.line_id)}`} className={`panel line-card ${active ? "active" : ""}`}>
      <div className="line-card-top">
        <div>
          <strong>{l.name}</strong>
          <span className="mono muted"> {l.line_id}</span>
        </div>
        <span className="status-pill" style={{ color, borderColor: color }}>{l.seen ? CAT_LABEL[l.category] : "Never seen"}</span>
      </div>
      {l.category !== "running" && l.reason_label && (
        <p className="line-reason" style={{ color }}>{l.reason_label} · for {since(l.since)}</p>
      )}
      <div className="line-card-body">
        <OeeRing value={s.oee.oee} />
        <div className="line-card-facts">
          <FactorBars oee={s.oee} />
          <dl className="facts compact">
            <div><dt>Product</dt><dd className="mono">{l.product ?? "–"}</dd></div>
            <div><dt>Work order</dt><dd className="mono">{l.work_order ?? "–"}</dd></div>
            <div><dt>Speed</dt><dd>{l.seen ? `${(l.cur_speed_ppm ?? 0).toFixed(0)} / ${l.rated_speed_ppm} ppm` : "–"}</dd></div>
            <div><dt>Good · rejects</dt><dd>{s.oee.good.toLocaleString()} · {s.oee.rejects.toLocaleString()}
              <span className="muted">{s.oee.reject_pct != null ? ` (${s.oee.reject_pct.toFixed(1)}%)` : ""}</span></dd></div>
          </dl>
          <div className="speed-bar" title="current speed vs rated speed"><span style={{ width: `${speedPct}%` }} /></div>
        </div>
      </div>
      {s.unclassified > 0 && (
        <p className="small warn">{s.unclassified === 1 ? "1 stop needs a reason" : `${s.unclassified} stops need a reason`}</p>
      )}
    </a>
  );
}

function Detail({ d, reasons, tz, alertTick, canOperate, isAdmin, onChanged }: {
  d: LineDetail; reasons: Map<number, Reason>; tz: string; alertTick: number; canOperate: boolean; isAdmin: boolean;
  onChanged: () => void;
}) {
  const groups = useMemo(() => {
    const seen = new Set<string>(["running"]);
    d.stops.forEach((s) => seen.add(groupOf(s, reasons)));
    return Object.keys(GROUP_COLOR).filter((g) => seen.has(g));
  }, [d.stops, reasons]);

  return (
    <>
      <section className="panel">
        <h2>{d.line.name} · state over the window</h2>
        <StateTimeline start={d.start} end={d.end} dataFrom={d.data_from} stops={d.stops} reasons={reasons} tz={tz} />
        <div className="legend">
          {groups.map((g) => <span key={g}><i className="sw" style={{ background: GROUP_COLOR[g], borderColor: GROUP_COLOR[g] }} /> {GROUP_LABEL[g]}</span>)}
        </div>
      </section>

      <div className="lines-grid">
        <section className="panel">
          <h2>Where the time went</h2>
          <LossBar oee={d.oee} />
        </section>
        <section className="panel">
          <h2>Packs per {duration(d.bucket_s)} <span className="panel-note">bars: good / rejects · line: OEE</span></h2>
          <OutputChart buckets={d.buckets} tz={tz} />
        </section>
        <section className="panel">
          <h2>Unplanned stops by reason</h2>
          <Pareto rows={d.pareto} reasons={reasons} />
        </section>
        <section className="panel">
          <h2>Rejects by cause</h2>
          <DefectBars defects={d.defects} />
          <h2 className="gap">Open alerts for this line</h2>
          <AlertList tick={alertTick} canAck={canOperate} lineId={d.line.line_id} />
        </section>
      </div>

      <section className="panel">
        <h2>Stops <span className="panel-note">newest first · the PLC's own reason stays in the record</span></h2>
        <StopTable stops={d.stops} reasons={reasons} tz={tz} lineId={d.line.line_id} canOperate={canOperate}
          isAdmin={isAdmin} onChanged={onChanged} />
      </section>
    </>
  );
}

function StopTable({ stops, reasons, tz, lineId, canOperate, isAdmin, onChanged }: {
  stops: Stop[]; reasons: Map<number, Reason>; tz: string; lineId: string; canOperate: boolean; isAdmin: boolean;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState<number | null>(null);
  const [code, setCode] = useState<number>(0);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const choices = [...reasons.values()].filter((r) => r.code !== 900 && (isAdmin || r.category === "down"));

  const save = async (s: Stop) => {
    setBusy(true);
    setError(null);
    try {
      await api.post(`/api/lines/${encodeURIComponent(lineId)}/stops/${s.id}/reason`, { reason_code: code, note: note.trim() || null });
      setEditing(null);
      setNote("");
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (stops.length === 0) return <p className="muted">No stops in this window.</p>;
  return (
    <>
      {error && <p className="error small">{error}</p>}
      <div className="table-wrap short">
        <table className="order-table stop-table">
          <thead>
            <tr><th>Start</th><th>Length</th><th>Reason</th><th>Kind</th><th>Product</th><th>Classified</th><th /></tr>
          </thead>
          <tbody>
            {stops.map((s) => {
              const g = groupOf(s, reasons);
              const canEdit = canOperate && s.category !== "no_data" && (isAdmin || s.category === "down");
              return (
                <tr key={s.id} className={s.reason_code === 900 && s.category === "down" ? "needs-reason" : ""}>
                  <td className="num">{clock(s.started_at, tz)}</td>
                  <td className="num">{duration(s.duration_s)}{!s.ended_at && <span className="badge live-badge">now</span>}</td>
                  <td>
                    <span className="sw" style={{ background: GROUP_COLOR[g], borderColor: GROUP_COLOR[g] }} /> {s.label}
                    {s.plc_label && s.plc_reason_code !== s.reason_code && <span className="muted small"> (PLC: {s.plc_label})</span>}
                    {s.note && <span className="muted small"> · {s.note}</span>}
                  </td>
                  <td className="muted">{s.category === "down" ? "unplanned" : s.category === "planned" ? "planned" : "no data"}</td>
                  <td className="mono">{s.product ?? ""}</td>
                  <td className="muted">{s.classified_by ?? ""}</td>
                  <td className="actions">
                    {canEdit && editing !== s.id && (
                      <button className="link-btn" onClick={() => { setEditing(s.id); setCode(0); setError(null); }}>
                        {s.reason_code === 900 ? "Give reason" : "Change"}
                      </button>
                    )}
                    {editing === s.id && (
                      <span className="classify">
                        <select value={code} onChange={(e) => setCode(Number(e.target.value))} aria-label="Reason">
                          <option value={0} disabled>Reason…</option>
                          {choices.map((r) => <option key={r.code} value={r.code}>{r.code} · {r.label}</option>)}
                        </select>
                        <input placeholder="Note (optional)" maxLength={200} value={note} onChange={(e) => setNote(e.target.value)} />
                        <button className="btn primary" disabled={busy || code === 0} onClick={() => void save(s)}>Save</button>
                        <button className="btn ghost" disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {canOperate && !isAdmin && <p className="muted small">Operators can change an unplanned stop's reason; marking a stop as planned needs an admin (it changes the availability figure).</p>}
    </>
  );
}
