import { useEffect, useRef, useState, type PointerEvent } from "react";
import { FloorGrid, MapDefs, ZoneShape } from "../components/ZoneShape";
import type { Pt, Rect, ZoneType } from "../types";
import type { SetupLayout, SetupZone, Slot } from "./types";

export type Tool = "select" | ZoneType;

interface Props {
  layout: SetupLayout;
  editable: boolean;
  tool: Tool;
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onCreate?: (type: ZoneType, geometry: { rect?: Rect; points?: Pt[] }) => void;
  onChangeGeometry?: (zone: SetupZone, geometry: { rect?: Rect; points?: Pt[] }) => void;
  slots?: Slot[]; // step 3: stop points coloured by mapped / unmapped
  scalePick?: { points: Pt[]; onPick: (p: Pt) => void } | null; // step 1: two clicks on the floor plan
  homes?: { id: string; x: number; y: number }[]; // step 4: where each robot will park
}

/** Default size for a stop point placed with a single click (no drag). */
const CLICK_SIZE: Record<ZoneType, [number, number]> = {
  rack: [10, 1.2],
  pickup: [2, 2],
  dropoff: [3, 3],
  charger: [2.4, 2.4],
  no_go: [3, 3],
};

type Drag =
  | { kind: "draw"; start: Pt; now: Pt }
  | { kind: "move"; zone: SetupZone; start: Pt; now: Pt }
  | { kind: "resize"; zone: SetupZone; start: Pt; now: Pt };

const round = (v: number) => Math.round(v * 1000) / 1000;

/**
 * Map editor in meters. Everything is drawn in an SVG whose viewBox is the warehouse,
 * so a pointer position converts to meters with the SVG's own screen matrix.
 */
export function SetupCanvas(props: Props) {
  const { layout, editable, tool, selectedId, onSelect, slots, scalePick, homes } = props;
  const svgRef = useRef<SVGSVGElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [poly, setPoly] = useState<Pt[]>([]);
  const [hover, setHover] = useState<Pt | null>(null);
  const W = layout.width_m;
  const H = layout.height_m;
  const g = layout.grid_size_m;
  const pad = 1.2;
  const snap = (v: number) => Math.round(v / g) * g;
  const snapPt = (p: Pt): Pt => [round(snap(p[0])), round(snap(p[1]))];
  const clampPt = (p: Pt): Pt => [Math.min(W, Math.max(0, p[0])), Math.min(H, Math.max(0, p[1]))];

  // floor plan: before a scale is set, stretch it over the current map width so it can be clicked
  const img = layout.map_image;
  const mpp = img?.width_px ? layout.meters_per_px ?? W / img.width_px : null;
  const imageBox = img && mpp && img.width_px && img.height_px
    ? { url: img.url, width_m: img.width_px * mpp, height_m: img.height_px * mpp }
    : null;

  useEffect(() => setPoly([]), [tool, layout.id]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPoly([]);
        setDrag(null);
      }
      if (e.key === "Enter" && poly.length >= 3) finishPolygon();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const toMeters = (e: { clientX: number; clientY: number }): Pt => {
    const svg = svgRef.current!;
    const pt = svg.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const m = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    return [m.x, m.y];
  };

  const finishPolygon = () => {
    if (poly.length >= 3) props.onCreate?.("no_go", { points: poly });
    setPoly([]);
  };

  // ----------------------------------------------------------- pointer handlers
  const onBackgroundDown = (e: PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    const p = clampPt(toMeters(e));
    if (scalePick) {
      if (mpp) scalePick.onPick([round(p[0] / mpp), round(p[1] / mpp)]); // image pixels
      return;
    }
    if (!editable || tool === "select") {
      onSelect(null);
      return;
    }
    if (tool === "no_go") {
      const sp = snapPt(p);
      if (poly.length >= 3 && Math.hypot(sp[0] - poly[0][0], sp[1] - poly[0][1]) < g * 0.6) {
        finishPolygon(); // clicked the first point again
      } else if (!poly.some((q) => q[0] === sp[0] && q[1] === sp[1])) {
        setPoly([...poly, sp]);
      }
      return;
    }
    (e.target as Element).setPointerCapture?.(e.pointerId);
    setDrag({ kind: "draw", start: snapPt(p), now: snapPt(p) });
  };

  const onZoneDown = (z: SetupZone) => (e: PointerEvent<SVGGElement>) => {
    if (scalePick || e.button !== 0) return;
    if (editable && tool !== "select") return; // let drawing tools draw on top of zones
    e.stopPropagation();
    onSelect(z.id);
    if (!editable) return;
    (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
    const p = toMeters(e);
    setDrag({ kind: "move", zone: z, start: p, now: p });
  };

  const onHandleDown = (z: SetupZone) => (e: PointerEvent<SVGCircleElement>) => {
    e.stopPropagation();
    (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
    const p = toMeters(e);
    setDrag({ kind: "resize", zone: z, start: p, now: p });
  };

  const onMove = (e: PointerEvent<SVGSVGElement>) => {
    const p = clampPt(toMeters(e));
    setHover(snapPt(p));
    if (!drag) return;
    setDrag({ ...drag, now: drag.kind === "draw" ? snapPt(p) : p });
  };

  const onUp = () => {
    if (!drag) return;
    const d = drag;
    setDrag(null);
    if (d.kind === "draw") {
      const [x0, y0] = d.start;
      const [x1, y1] = d.now;
      let rect: Rect = [Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0)];
      if (rect[2] < g || rect[3] < g) {
        // a click, not a drag: place a default-sized zone centred on the click
        const [w, h] = CLICK_SIZE[tool as ZoneType];
        rect = [snap(x0 - w / 2), snap(y0 - h / 2), w, h];
        rect[0] = Math.min(Math.max(0, rect[0]), W - w);
        rect[1] = Math.min(Math.max(0, rect[1]), H - h);
      }
      props.onCreate?.(tool as ZoneType, { rect: rect.map(round) as Rect });
      return;
    }
    const geo = draggedGeometry(d);
    if (geo) props.onChangeGeometry?.(d.zone, geo);
  };

  const draggedGeometry = (d: Drag): { rect?: Rect; points?: Pt[] } | null => {
    if (d.kind === "draw") return null;
    const dx = snap(d.now[0] - d.start[0]);
    const dy = snap(d.now[1] - d.start[1]);
    if (dx === 0 && dy === 0) return null;
    const z = d.zone;
    if (d.kind === "move") {
      if (z.rect) return { rect: [round(z.rect[0] + dx), round(z.rect[1] + dy), z.rect[2], z.rect[3]] };
      return { points: (z.points ?? []).map(([x, y]) => [round(x + dx), round(y + dy)] as Pt) };
    }
    if (!z.rect) return null;
    return { rect: [z.rect[0], z.rect[1], round(Math.max(g, z.rect[2] + dx)), round(Math.max(g, z.rect[3] + dy))] };
  };

  // zone geometry while it is being dragged
  const shown = (z: SetupZone) => {
    if (drag && drag.kind !== "draw" && drag.zone.id === z.id) {
      const geo = draggedGeometry(drag);
      if (geo) return { rect: geo.rect ?? null, points: geo.points ?? null };
    }
    return { rect: z.rect, points: z.points };
  };

  const zones = layout.zones ?? [];
  const selected = zones.find((z) => z.id === selectedId) ?? null;
  const drawRect = drag?.kind === "draw"
    ? [Math.min(drag.start[0], drag.now[0]), Math.min(drag.start[1], drag.now[1]),
       Math.abs(drag.now[0] - drag.start[0]), Math.abs(drag.now[1] - drag.start[1])]
    : null;
  const cursor = scalePick ? "crosshair" : editable && tool !== "select" ? "crosshair" : "default";

  return (
    <svg
      ref={svgRef}
      className="map setup-map"
      viewBox={`${-pad} ${-pad} ${W + pad * 2} ${H + pad * 2}`}
      style={{ cursor, touchAction: "none" }}
      onPointerDown={onBackgroundDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerLeave={() => setHover(null)}
      onDoubleClick={() => tool === "no_go" && finishPolygon()}
      role="application"
      aria-label="Warehouse layout editor"
    >
      <MapDefs />
      <FloorGrid W={W} H={H} image={imageBox} />
      {g < 1 && editable && tool !== "select" && hover && (
        <circle cx={hover[0]} cy={hover[1]} r={0.12} className="snap-dot" />
      )}

      {zones.map((z) => {
        const geo = shown(z);
        return (
          <ZoneShape key={z.id} type={z.type} name={z.type === "rack" ? z.name : `${z.key}`} rect={geo.rect}
            points={geo.points} bays={z.bays} selected={z.id === selectedId} onPointerDown={onZoneDown(z)} />
        );
      })}

      {selected?.rect && editable && tool === "select" && !scalePick && (() => {
        const r = shown(selected).rect ?? selected.rect;
        return <circle cx={r[0] + r[2]} cy={r[1] + r[3]} r={0.35} className="resize-handle" onPointerDown={onHandleDown(selected)} />;
      })()}

      {slots?.map((s, i) =>
        // one dot per bay (levels share the stop point)
        i === 0 || slots[i - 1].rack_key !== s.rack_key || slots[i - 1].bay !== s.bay ? (
          <circle key={s.id} cx={s.access[0]} cy={s.access[1]} r={0.22}
            className={`stop-dot ${slots.filter((o) => o.rack_key === s.rack_key && o.bay === s.bay).every((o) => o.code) ? "mapped" : "unmapped"}`} />
        ) : null,
      )}

      {homes?.map((h) => (
        <g key={h.id} transform={`translate(${h.x} ${h.y})`} className="home-marker">
          <circle r={0.5} />
          <text y={-0.8} className="robot-label">{h.id}</text>
        </g>
      ))}

      {drawRect && <rect x={drawRect[0]} y={drawRect[1]} width={drawRect[2]} height={drawRect[3]} className={`draft-shape ${tool}`} />}
      {poly.length > 0 && (
        <g className="draft-poly">
          <polyline points={[...poly, ...(hover ? [hover] : [])].map((p) => p.join(",")).join(" ")} />
          {poly.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={i === 0 ? 0.3 : 0.18} />)}
        </g>
      )}
      {scalePick && mpp && scalePick.points.map((p, i) => (
        <g key={i} className="scale-pin">
          <circle cx={p[0] * mpp} cy={p[1] * mpp} r={0.35} />
          {i === 1 && <line x1={scalePick.points[0][0] * mpp} y1={scalePick.points[0][1] * mpp} x2={p[0] * mpp} y2={p[1] * mpp} />}
        </g>
      ))}
    </svg>
  );
}
