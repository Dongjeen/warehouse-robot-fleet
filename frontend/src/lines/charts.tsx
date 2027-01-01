import type { Bucket, Oee, ParetoRow, Reason, Stop } from "./types";

/** Colours by what kind of time it was (running, fault, material, changeover, planned, ...). */
export const GROUP_COLOR: Record<string, string> = {
  running: "#4ade80",
  fault: "#f87171",
  material: "#fbbf24",
  changeover: "#a78bfa",
  planned: "#60a5fa",
  unknown: "#f472b6",
  no_data: "#475569",
};

export const GROUP_LABEL: Record<string, string> = {
  running: "Running",
  fault: "Machine fault",
  material: "Material (starved / blocked)",
  changeover: "Changeover / roll change",
  planned: "Planned stop",
  unknown: "Unknown: needs a reason",
  no_data: "No PLC data",
};

export function groupOf(stop: { category: string; reason_code: number }, reasons: Map<number, Reason>): string {
  if (stop.category === "no_data") return "no_data";
  if (stop.category === "planned") return "planned";
  return reasons.get(stop.reason_code)?.group ?? "unknown";
}

export const pct = (v: number | null | undefined, digits = 0) => (v == null ? "–" : `${(v * 100).toFixed(digits)}%`);

export function duration(s: number): string {
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 600) {
    const sec = Math.round(s % 60);
    return sec ? `${Math.floor(s / 60)} min ${sec} s` : `${Math.floor(s / 60)} min`;
  }
  if (s < 3600) return `${Math.round(s / 60)} min`;
  const h = Math.floor(s / 3600);
  const m = Math.round((s % 3600) / 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

export function clock(iso: string, tz: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", timeZone: tz });
}

/** OEE as a ring, with the three factors under it. */
export function OeeRing({ value, size = 96 }: { value: number | null; size?: number }) {
  const r = size / 2 - 7;
  const c = 2 * Math.PI * r;
  const v = value ?? 0;
  const color = value == null ? "#334155" : v >= 0.75 ? "#4ade80" : v >= 0.6 ? "#fbbf24" : "#f87171";
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="oee-ring" role="img"
      aria-label={`OEE ${pct(value)}`}>
      <circle cx={size / 2} cy={size / 2} r={r} className="ring-bg" />
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={color} strokeWidth={8} strokeLinecap="round"
        strokeDasharray={`${c * v} ${c}`} transform={`rotate(-90 ${size / 2} ${size / 2})`} />
      <text x="50%" y="48%" textAnchor="middle" className="ring-value">{pct(value)}</text>
      <text x="50%" y="66%" textAnchor="middle" className="ring-label">OEE</text>
    </svg>
  );
}

export function FactorBars({ oee }: { oee: Oee }) {
  const rows: [string, number | null, string][] = [
    ["Availability", oee.availability, "running ÷ planned production time"],
    ["Performance", oee.performance, "packs ÷ packs at rated speed"],
    ["Quality", oee.quality, "good ÷ all packs"],
  ];
  return (
    <div className="factors">
      {rows.map(([label, v, hint]) => (
        <div key={label} className="factor" title={hint}>
          <span className="factor-label">{label}</span>
          <span className="factor-bar"><span style={{ width: `${(v ?? 0) * 100}%` }} /></span>
          <span className="factor-num">{pct(v, 1)}</span>
        </div>
      ))}
    </div>
  );
}

/** What happened to the planned production time: productive, then the three losses. */
export function LossBar({ oee }: { oee: Oee }) {
  const l = oee.losses_s;
  const total = l.productive + l.quality + l.performance + l.availability;
  const parts: [string, number, string][] = [
    ["Fully productive", l.productive, "#4ade80"],
    ["Quality loss (rejects)", l.quality, "#f472b6"],
    ["Performance loss (slow running)", l.performance, "#fbbf24"],
    ["Availability loss (unplanned stops)", l.availability, "#f87171"],
  ];
  if (total <= 0) return <p className="muted">No production time in this window yet.</p>;
  return (
    <div>
      <div className="loss-bar">
        {parts.map(([label, s, color]) => s > 0 && (
          <span key={label} style={{ width: `${(100 * s) / total}%`, background: color }} title={`${label}: ${duration(s)}`} />
        ))}
      </div>
      <ul className="loss-legend">
        {parts.map(([label, s, color]) => (
          <li key={label}><span className="sw" style={{ background: color, borderColor: color }} /> {label}
            <strong>{duration(s)}</strong><span className="muted">{((100 * s) / total).toFixed(0)}%</span></li>
        ))}
      </ul>
      <p className="muted small">
        Planned production time {duration(oee.planned_production_s)}. Not counted: planned stops {duration(oee.planned_s)}
        {oee.no_data_s > 0 ? `, no PLC data ${duration(oee.no_data_s)}` : ""}.
      </p>
    </div>
  );
}

/** The window as one strip: green while running, a colour per kind of stop. */
export function StateTimeline({ start, end, dataFrom, stops, reasons, tz }: {
  start: string; end: string; dataFrom: string | null; stops: Stop[]; reasons: Map<number, Reason>; tz: string;
}) {
  const W = 1000;
  const H = 46;
  const t0 = new Date(start).getTime();
  const t1 = new Date(end).getTime();
  const x = (t: number) => ((Math.min(t1, Math.max(t0, t)) - t0) / (t1 - t0)) * W;
  const from = dataFrom ? new Date(dataFrom).getTime() : t1;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => t0 + f * (t1 - t0));
  return (
    <svg className="timeline-strip" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
      aria-label="Line state over the window">
      <rect x={0} y={4} width={W} height={24} className="strip-empty" />
      <rect x={x(from)} y={4} width={Math.max(0, W - x(from))} height={24} fill={GROUP_COLOR.running} opacity={0.85} />
      {stops.map((s) => {
        const a = x(new Date(s.started_at).getTime());
        const b = x(s.ended_at ? new Date(s.ended_at).getTime() : t1);
        return (
          <rect key={s.id} x={a} y={4} width={Math.max(1.5, b - a)} height={24} fill={GROUP_COLOR[groupOf(s, reasons)]}>
            <title>{`${clock(s.started_at, tz)} ${s.label} · ${duration(s.duration_s)}`}</title>
          </rect>
        );
      })}
      {ticks.map((t, i) => (
        <text key={i} x={(i / 4) * W} y={42} className="chart-axis"
          textAnchor={i === 0 ? "start" : i === 4 ? "end" : "middle"}>{i === 4 ? "now" : clock(new Date(t).toISOString(), tz)}</text>
      ))}
    </svg>
  );
}

/** Good packs and rejects per bucket, with the OEE of each bucket as a line. */
export function OutputChart({ buckets, tz }: { buckets: Bucket[]; tz: string }) {
  const W = 640;
  const H = 200;
  const padL = 40;
  const padR = 34;
  const padB = 22;
  const top = 10;
  const max = Math.max(10, ...buckets.map((b) => b.good + b.rejects));
  const n = Math.max(1, buckets.length);
  const bw = (W - padL - padR) / n;
  const y = (v: number) => top + (1 - v / max) * (H - padB - top);
  const yOee = (v: number) => top + (1 - v) * (H - padB - top);
  const pts = buckets.map((b, i) => (b.oee == null ? null : [padL + bw * (i + 0.5), yOee(b.oee)] as const))
    .filter((p): p is readonly [number, number] => p !== null);
  const every = Math.ceil(n / 6);
  return (
    <svg className="output-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Packs per period and OEE">
      {[0, 0.5, 1].map((f) => (
        <g key={f}>
          <line x1={padL} x2={W - padR} y1={y(max * f)} y2={y(max * f)} className="chart-grid" />
          <text x={padL - 6} y={y(max * f) + 4} className="chart-axis" textAnchor="end">{Math.round(max * f)}</text>
          <text x={W - padR + 6} y={yOee(f) + 4} className="chart-axis oee">{f * 100}%</text>
        </g>
      ))}
      {buckets.map((b, i) => {
        const x0 = padL + bw * i + bw * 0.15;
        const w = bw * 0.7;
        return (
          <g key={b.start}>
            <rect x={x0} y={y(b.good)} width={w} height={Math.max(0, y(0) - y(b.good))} className="bar-good" />
            <rect x={x0} y={y(b.good + b.rejects)} width={w} height={Math.max(0, y(b.good) - y(b.good + b.rejects))}
              className="bar-reject" />
            <title>{`${clock(b.start, tz)}: ${b.good} good, ${b.rejects} rejects, OEE ${pct(b.oee)}`}</title>
            {i % every === 0 && <text x={x0 + w / 2} y={H - 6} className="chart-axis" textAnchor="middle">{clock(b.start, tz)}</text>}
          </g>
        );
      })}
      {pts.length > 1 && <polyline points={pts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" ")} className="oee-line" />}
      {pts.map(([px, py], i) => <circle key={i} cx={px} cy={py} r={2.5} className="oee-dot" />)}
    </svg>
  );
}

/** Unplanned stop time by reason, longest first, with the running total (Pareto). */
export function Pareto({ rows, reasons }: { rows: ParetoRow[]; reasons: Map<number, Reason> }) {
  if (rows.length === 0) return <p className="muted">No unplanned stops in this window.</p>;
  const max = rows[0].seconds || 1;
  return (
    <ul className="pareto">
      {rows.slice(0, 8).map((r) => {
        const g = reasons.get(r.reason_code)?.group ?? "unknown";
        return (
          <li key={r.reason_code}>
            <span className="pareto-label">{r.label}</span>
            <span className="pareto-bar"><span style={{ width: `${(100 * r.seconds) / max}%`, background: GROUP_COLOR[g] }} /></span>
            <span className="pareto-num">{duration(r.seconds)}</span>
            <span className="pareto-meta muted">{r.stops}× · {r.cumulative_pct.toFixed(0)}%</span>
          </li>
        );
      })}
    </ul>
  );
}

const DEFECT_LABEL: Record<string, string> = { seal: "Seal", print: "Print register", weight: "Weight", zipper: "Zipper" };

export function DefectBars({ defects }: { defects: Record<string, number> }) {
  const total = Object.values(defects).reduce((a, b) => a + b, 0);
  if (total === 0) return <p className="muted">No rejects in this window.</p>;
  return (
    <ul className="pareto defects">
      {Object.entries(defects).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
        <li key={k}>
          <span className="pareto-label">{DEFECT_LABEL[k] ?? k}</span>
          <span className="pareto-bar"><span style={{ width: `${(100 * n) / total}%`, background: "#f472b6" }} /></span>
          <span className="pareto-num">{n}</span>
          <span className="pareto-meta muted">{((100 * n) / total).toFixed(0)}%</span>
        </li>
      ))}
    </ul>
  );
}
