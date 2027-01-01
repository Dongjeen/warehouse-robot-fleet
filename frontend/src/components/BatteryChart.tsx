interface Props {
  points: { ts: string; battery_pct: number; status: string }[];
  warn: number;
  ret: number;
  minutes: number;
}

/** Battery over the last `minutes`, with the robot's warning and return levels. Plain SVG. */
export function BatteryChart({ points, warn, ret, minutes }: Props) {
  const W = 600;
  const H = 160;
  const padL = 34;
  const padB = 20;
  const end = Date.now();
  const start = end - minutes * 60_000;
  const x = (t: number) => padL + ((t - start) / (end - start)) * (W - padL - 6);
  const y = (pct: number) => 6 + (1 - pct / 100) * (H - padB - 6);
  const pts = points.map((p) => [x(new Date(p.ts).getTime()), y(p.battery_pct), p.status === "charging"] as const);
  const line = pts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" ");
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => start + f * (end - start));

  return (
    <svg className="battery-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Battery over the last ${minutes} minutes`}>
      {[0, 50, 100].map((v) => (
        <g key={v}>
          <line x1={padL} x2={W - 6} y1={y(v)} y2={y(v)} className="chart-grid" />
          <text x={padL - 6} y={y(v) + 4} className="chart-axis" textAnchor="end">{v}%</text>
        </g>
      ))}
      <line x1={padL} x2={W - 6} y1={y(warn)} y2={y(warn)} className="chart-level warn" />
      <text x={padL + 4} y={y(warn) - 4} className="chart-axis warn">warning {warn}%</text>
      <line x1={padL} x2={W - 6} y1={y(ret)} y2={y(ret)} className="chart-level ret" />
      <text x={padL + 4} y={y(ret) + 12} className="chart-axis ret">return {ret}%</text>
      {ticks.map((t, i) => (
        <text key={i} x={x(t)} y={H - 4} className="chart-axis" textAnchor={i === 0 ? "start" : i === 4 ? "end" : "middle"}>
          {i === 4 ? "now" : `-${Math.round((end - t) / 60_000)} min`}
        </text>
      ))}
      {pts.length > 1 && <polyline points={line} className="chart-line" />}
      {pts.filter(([, , charging]) => charging).map(([px, py], i) => (
        <circle key={i} cx={px} cy={py} r={2} className="chart-charging" />
      ))}
      {pts.length === 0 && <text x={W / 2} y={H / 2} className="chart-axis" textAnchor="middle">No samples yet</text>}
    </svg>
  );
}
