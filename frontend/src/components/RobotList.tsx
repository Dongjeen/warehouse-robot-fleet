import type { RobotState } from "../types";
import { STATUS_COLOR, STATUS_LABEL, batteryColor } from "../status";

interface Props {
  robots: RobotState[];
  selected: string | null;
  onSelect: (id: string) => void;
}

function ago(iso: string): string {
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  return s < 60 ? `${s}s ago` : `${Math.round(s / 60)}m ago`;
}

export function RobotList({ robots, selected, onSelect }: Props) {
  if (robots.length === 0) return <p className="muted">Waiting for the first telemetry…</p>;
  return (
    <ul className="robot-list">
      {robots.map((r) => (
        <li key={r.robot_id}>
          <button className={`robot-card ${r.robot_id === selected ? "selected" : ""}`} onClick={() => onSelect(r.robot_id)}>
            <div className="robot-card-top">
              <span className="robot-id">{r.robot_id}</span>
              <span className="status-pill" style={{ color: STATUS_COLOR[r.status], borderColor: STATUS_COLOR[r.status] }}>
                {STATUS_LABEL[r.status]}
              </span>
            </div>
            <div className="battery">
              <div className="battery-bar">
                <div style={{ width: `${r.battery_pct}%`, background: batteryColor(r.battery_pct) }} />
              </div>
              <span className="battery-num">{r.battery_pct.toFixed(0)}%</span>
            </div>
            <dl className="robot-meta">
              <div><dt>Position</dt><dd>{r.x.toFixed(1)}, {r.y.toFixed(1)} m</dd></div>
              <div><dt>Speed</dt><dd>{r.speed_mps.toFixed(1)} m/s</dd></div>
              <div><dt>Last seen</dt><dd>{ago(r.last_seen_at)}</dd></div>
            </dl>
          </button>
        </li>
      ))}
    </ul>
  );
}
