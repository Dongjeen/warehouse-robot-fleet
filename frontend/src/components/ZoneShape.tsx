import { useEffect, useState } from "react";
import { authFetch } from "../auth";
import type { PointerEvent } from "react";
import type { Pt, Rect, ZoneType } from "../types";

export const ZONE_STYLE: Record<ZoneType, { fill: string; stroke: string }> = {
  rack: { fill: "#1e293b", stroke: "#334155" },
  charger: { fill: "rgba(74,222,128,0.10)", stroke: "#4ade80" },
  dropoff: { fill: "rgba(96,165,250,0.12)", stroke: "#60a5fa" },
  pickup: { fill: "rgba(251,191,36,0.10)", stroke: "#fbbf24" },
  no_go: { fill: "url(#nogo)", stroke: "#f87171" },
};

export const ZONE_LABEL: Record<ZoneType, string> = {
  rack: "Rack",
  pickup: "Pickup",
  dropoff: "Drop-off",
  charger: "Charger",
  no_go: "No-go",
};

interface Props {
  type: ZoneType;
  name: string;
  rect: Rect | null;
  points: Pt[] | null;
  bays?: number | null;
  selected?: boolean;
  onPointerDown?: (e: PointerEvent<SVGGElement>) => void;
}

export function centroid(rect: Rect | null, points: Pt[] | null): Pt {
  if (rect) return [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2];
  const pts = points ?? [];
  return [pts.reduce((s, p) => s + p[0], 0) / pts.length, pts.reduce((s, p) => s + p[1], 0) / pts.length];
}

/** One zone in map meters (SVG units = meters). Used by the live map and the setup editor. */
export function ZoneShape({ type, name, rect, points, bays, selected, onPointerDown }: Props) {
  const st = ZONE_STYLE[type];
  const stroke = selected ? "#22d3ee" : st.stroke;
  const sw = selected ? 0.14 : 0.08;
  const [cx, cy] = centroid(rect, points);
  const top = rect ? rect[1] : Math.min(...(points ?? [[0, 0]]).map((p) => p[1]));
  return (
    <g className={`zone ${type} ${selected ? "selected" : ""}`} onPointerDown={onPointerDown}>
      {rect ? (
        <rect x={rect[0]} y={rect[1]} width={rect[2]} height={rect[3]} fill={st.fill} stroke={stroke} strokeWidth={sw} rx={0.15} />
      ) : (
        <polygon points={(points ?? []).map((p) => p.join(",")).join(" ")} fill={st.fill} stroke={stroke} strokeWidth={sw} />
      )}
      {type === "rack" && rect && bays && bays > 1 &&
        Array.from({ length: bays - 1 }, (_, i) => {
          const horizontal = rect[2] >= rect[3];
          const t = (i + 1) / bays;
          return horizontal ? (
            <line key={i} x1={rect[0] + rect[2] * t} y1={rect[1]} x2={rect[0] + rect[2] * t} y2={rect[1] + rect[3]} stroke="#334155" strokeWidth={0.05} />
          ) : (
            <line key={i} x1={rect[0]} y1={rect[1] + rect[3] * t} x2={rect[0] + rect[2]} y2={rect[1] + rect[3] * t} stroke="#334155" strokeWidth={0.05} />
          );
        })}
      {type === "rack" ? (
        <text x={cx} y={cy} className="zone-label rack">{name.replace(/^Rack /, "")}</text>
      ) : type === "no_go" && points ? (
        <text x={cx} y={cy} className={`zone-label ${type}`}>{name}</text>
      ) : (
        // small zones: label just above the top edge
        <text x={cx} y={top - 0.35} className={`zone-label ${type}`}>{name}</text>
      )}
    </g>
  );
}

export function MapDefs() {
  return (
    <defs>
      <pattern id="nogo" width="0.8" height="0.8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="0.8" height="0.8" fill="rgba(248,113,113,0.06)" />
        <line x1="0" y1="0" x2="0" y2="0.8" stroke="rgba(248,113,113,0.45)" strokeWidth="0.25" />
      </pattern>
    </defs>
  );
}

/** The floor-plan image needs the access token too, so it is fetched and shown as a blob: URL
 * (an <image href> can't send an Authorization header). */
function useAuthedImage(url: string | undefined): string | null {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    if (!url) {
      setSrc(null);
      return;
    }
    let objectUrl: string | null = null;
    let cancelled = false;
    authFetch(url)
      .then((r) => (r.ok ? r.blob() : null))
      .then((b) => {
        if (cancelled || !b) return;
        objectUrl = URL.createObjectURL(b);
        setSrc(objectUrl);
      })
      .catch(() => setSrc(null));
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [url]);
  return src;
}

export function FloorGrid({ W, H, image }: { W: number; H: number; image?: { url: string; width_m: number; height_m: number } | null }) {
  const src = useAuthedImage(image?.url);
  return (
    <>
      <rect x={0} y={0} width={W} height={H} className="floor" />
      {image && src && (
        <image href={src} x={0} y={0} width={image.width_m} height={image.height_m} preserveAspectRatio="none" className="floor-image" />
      )}
      {Array.from({ length: Math.floor(W) + 1 }, (_, i) => (
        <line key={`v${i}`} x1={i} y1={0} x2={i} y2={H} className={i % 5 === 0 ? "grid major" : "grid"} />
      ))}
      {Array.from({ length: Math.floor(H) + 1 }, (_, i) => (
        <line key={`h${i}`} x1={0} y1={i} x2={W} y2={i} className={i % 5 === 0 ? "grid major" : "grid"} />
      ))}
      {Array.from({ length: Math.floor(W / 5) + 1 }, (_, i) => (
        <text key={`ax${i}`} x={i * 5} y={-0.4} className="axis">{i * 5}m</text>
      ))}
    </>
  );
}
