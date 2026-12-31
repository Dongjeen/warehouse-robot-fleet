import type { Order, RobotState, XY } from "../types";

interface Props {
  orders: Order[];
  robots: Record<string, RobotState>;
  colors: Record<string, string>;
}

const pts = (p: XY[]) => p.map(([x, y]) => `${x},${y}`).join(" ");

function distToSegment([px, py]: XY, [ax, ay]: XY, [bx, by]: XY): number {
  const dx = bx - ax, dy = by - ay;
  const l2 = dx * dx + dy * dy;
  const t = l2 === 0 ? 0 : Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / l2));
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

/** The part of a route the robot still has to drive: from the robot, along the leg it is on. */
function remaining(route: XY[], robot: XY | null): XY[] {
  if (!robot || route.length < 2) return route;
  let best = 0;
  let bestD = Infinity;
  for (let i = 0; i < route.length - 1; i++) {
    const d = distToSegment(robot, route[i], route[i + 1]);
    if (d < bestD) [best, bestD] = [i, d];
  }
  return [robot, ...route.slice(best + 1)];
}

/** Routes and pickup points of the open orders, drawn under the robots (SVG units = meters). */
export function OrderOverlay({ orders, robots, colors }: Props) {
  return (
    <g className="order-overlay">
      {orders.map((o) => {
        const waiting = o.status === "received" || o.status === "requeued";
        const color = !waiting && o.robot_id ? colors[o.robot_id] ?? "#94a3b8" : "#cbd5e1";
        const route = o.task?.route;
        const robot = o.robot_id ? robots[o.robot_id] : undefined;
        // what is still ahead: from the robot to the pickup, then on to the drop-off
        const at: XY | null = robot ? [robot.x, robot.y] : null;
        const ahead: XY[] = route && o.status === "assigned" ? remaining(route.to_pickup, at) : [];
        const carry: XY[] = !route ? [] : o.status === "delivering" ? remaining(route.to_dropoff, at) : route.to_dropoff;
        const [px, py] = o.pickup_xy;
        return (
          <g key={o.id} className={`order-mark ${o.status}`}>
            {ahead.length > 1 && <polyline points={pts(ahead)} className="route ahead" stroke={color} />}
            {carry.length > 1 && <polyline points={pts(carry)} className="route carry" stroke={color} />}
            {o.status !== "delivering" && (
              <g transform={`translate(${px} ${py})`}>
                <rect x={-0.32} y={-0.32} width={0.64} height={0.64} transform="rotate(45)"
                  className={`pick ${waiting ? "waiting" : ""}`} stroke={color} />
                <text y={0.95} className="pick-label" fill={color}>{o.location_code}</text>
              </g>
            )}
            {route && (
              <circle cx={o.dropoff_xy[0]} cy={o.dropoff_xy[1]} r={0.5} className="drop-ring" stroke={color} />
            )}
          </g>
        );
      })}
    </g>
  );
}
