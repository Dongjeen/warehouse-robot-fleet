import { useRef } from "react";
import type { Layout, Order, RobotState } from "../types";
import { OrderOverlay } from "./OrderOverlay";
import { FloorGrid, MapDefs, ZoneShape } from "./ZoneShape";
import { STATUS_COLOR } from "../status";

interface Props {
  layout: Layout;
  robots: RobotState[];
  selected: string | null;
  onSelect: (id: string | null) => void;
  orders?: Order[];
  routeColors?: Record<string, string>;
}

/** Map drawn in meters: the SVG viewBox is the warehouse size, so 1 unit = 1 m. */
export function WarehouseMap({ layout, robots, selected, onSelect, orders = [], routeColors = {} }: Props) {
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
      <MapDefs />
      <FloorGrid W={W} H={H} image={layout.map_image} />
      {layout.zones.map((z) => (
        <ZoneShape key={z.id} type={z.type} name={z.name} rect={z.rect} points={z.points} bays={z.bays} />
      ))}
      <OrderOverlay orders={orders} robots={Object.fromEntries(robots.map((r) => [r.robot_id, r]))} colors={routeColors} />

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
            <text y={-1.0} className="robot-label" style={routeColors[r.robot_id] && r.task_id ? { fill: routeColors[r.robot_id] } : undefined}>
              {r.robot_id}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
