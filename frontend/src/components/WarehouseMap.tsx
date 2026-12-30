import { useRef } from "react";
import type { Layout, RobotState, Zone } from "../types";
import { STATUS_COLOR } from "../status";

interface Props {
  layout: Layout;
  robots: RobotState[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}

const ZONE_STYLE: Record<Zone["type"], { fill: string; stroke: string }> = {
  rack: { fill: "#1e293b", stroke: "#334155" },
  charger: { fill: "rgba(74,222,128,0.10)", stroke: "#4ade80" },
  dropoff: { fill: "rgba(96,165,250,0.12)", stroke: "#60a5fa" },
  pickup: { fill: "rgba(251,191,36,0.10)", stroke: "#fbbf24" },
  no_go: { fill: "url(#nogo)", stroke: "#f87171" },
};

/** Map drawn in meters: the SVG viewBox is the warehouse size, so 1 unit = 1 m. */
export function WarehouseMap({ layout, robots, selected, onSelect }: Props) {
  const W = layout.width_m;
  const H = layout.height_m;
  const pad = 1.2;
  // Keep a continuous angle per robot so 359° → 1° turns 2°, not -358°.
  const angles = useRef<Record<string, number>>({});

  const angleFor = (r: RobotState) => {
    const prev = angles.current[r.robot_id];
    if (prev === undefined) return (angles.current[r.robot_id] = r.heading_deg);
    const delta = ((r.heading_deg - prev) % 360 + 540) % 360 - 180;
    return (angles.current[r.robot_id] = prev + delta);
  };

  return (
    <svg
      className="map"
      viewBox={`${-pad} ${-pad} ${W + pad * 2} ${H + pad * 2}`}
      onClick={() => onSelect(null)}
      role="img"
      aria-label="Warehouse map with live robot positions"
    >
      <defs>
        <pattern id="nogo" width="0.8" height="0.8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="0.8" height="0.8" fill="rgba(248,113,113,0.06)" />
          <line x1="0" y1="0" x2="0" y2="0.8" stroke="rgba(248,113,113,0.45)" strokeWidth="0.25" />
        </pattern>
      </defs>

      <rect x={0} y={0} width={W} height={H} className="floor" />
      {Array.from({ length: Math.floor(W) + 1 }, (_, i) => (
        <line key={`v${i}`} x1={i} y1={0} x2={i} y2={H} className={i % 5 === 0 ? "grid major" : "grid"} />
      ))}
      {Array.from({ length: Math.floor(H) + 1 }, (_, i) => (
        <line key={`h${i}`} x1={0} y1={i} x2={W} y2={i} className={i % 5 === 0 ? "grid major" : "grid"} />
      ))}
      {Array.from({ length: Math.floor(W / 5) + 1 }, (_, i) => (
        <text key={`ax${i}`} x={i * 5} y={-0.4} className="axis">{i * 5}m</text>
      ))}

      {layout.zones.map((z) => {
        const [x, y, w, h] = z.rect;
        const st = ZONE_STYLE[z.type];
        return (
          <g key={z.id}>
            <rect x={x} y={y} width={w} height={h} fill={st.fill} stroke={st.stroke} strokeWidth={0.08} rx={0.15} />
            {z.type === "rack" &&
              Array.from({ length: Math.floor(w / 2) - 1 }, (_, i) => (
                <line key={i} x1={x + (i + 1) * 2} y1={y} x2={x + (i + 1) * 2} y2={y + h} stroke="#334155" strokeWidth={0.05} />
              ))}
            {z.type === "rack" ? (
              <text x={x + w / 2} y={y + h / 2} className="zone-label rack">{z.name.replace("Rack ", "")}</text>
            ) : (
              // other zones are small: label them just above their top edge
              <text x={x + w / 2} y={y - 0.35} className={`zone-label ${z.type}`}>{z.name}</text>
            )}
          </g>
        );
      })}

      {robots.map((r) => {
        const color = STATUS_COLOR[r.status];
        const isSel = r.robot_id === selected;
        return (
          <g
            key={r.robot_id}
            className={`robot ${r.status}`}
            style={{ transform: `translate(${r.x}px, ${r.y}px)` }}
            onClick={(e) => {
              e.stopPropagation();
              onSelect(r.robot_id);
            }}
          >
            {isSel && <circle r={1.3} className="robot-halo" stroke={color} />}
            {r.status === "moving" && <circle r={0.75} className="robot-pulse" stroke={color} />}
            <g className="robot-body" style={{ transform: `rotate(${angleFor(r)}deg)` }}>
              <circle r={0.62} fill="#0b1220" stroke={color} strokeWidth={0.14} />
              <path d="M 0.55 0 L -0.25 -0.35 L -0.1 0 L -0.25 0.35 Z" fill={color} />
            </g>
            <text y={-1.0} className="robot-label">{r.robot_id}</text>
          </g>
        );
      })}
    </svg>
  );
}
