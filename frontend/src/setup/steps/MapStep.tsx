import { useEffect, useState } from "react";
import { api } from "../../api";
import type { Pt } from "../../types";
import type { StepProps } from "../SetupPage";
import type { SetupLayout } from "../types";

interface Props extends StepProps {
  scalePoints: Pt[] | null;
  setScalePoints: (p: Pt[] | null) => void;
}

/** Step 1: floor plan image, scale from two clicked points, map size and grid. */
export function MapStep({ layout, editable, reload, notify, scalePoints, setScalePoints }: Props) {
  const [name, setName] = useState(layout.name);
  const [distance, setDistance] = useState("20");
  const [size, setSize] = useState({ w: String(layout.width_m), h: String(layout.height_m) });
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setName(layout.name);
    setSize({ w: String(layout.width_m), h: String(layout.height_m) });
  }, [layout]);

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setBusy(true);
    try {
      await fn();
      await reload();
      if (ok) notify(ok);
    } catch (e) {
      notify((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const patch = (body: Partial<SetupLayout>, ok?: string) => run(() => api.patch(`/api/setup/layouts/${layout.id}`, body), ok);

  const upload = (file: File) =>
    run(() => api.raw("PUT", `/api/setup/layouts/${layout.id}/map-image`, file, file.type || "application/octet-stream"),
      "Floor plan uploaded. Now set its scale.");

  const applyScale = () => {
    if (!scalePoints || scalePoints.length < 2) return;
    run(() => api.post(`/api/setup/layouts/${layout.id}/scale`, { p1: scalePoints[0], p2: scalePoints[1], distance_m: Number(distance) }),
      "Scale set").then(() => setScalePoints(null));
  };

  const img = layout.map_image;
  return (
    <div className="step">
      <h2>1 · Floor plan</h2>
      <label className="field">
        <span>Layout name</span>
        <input value={name} disabled={!editable} maxLength={80} onChange={(e) => setName(e.target.value)}
          onBlur={() => name !== layout.name && name.trim() && patch({ name: name.trim() })} />
      </label>

      <h3>Floor plan image</h3>
      {img ? (
        <p className="muted small">{img.width_px} × {img.height_px} px · {layout.meters_per_px
          ? `1 px = ${(layout.meters_per_px * 100).toFixed(2)} cm`
          : <strong className="warn">scale not set</strong>}</p>
      ) : (
        <p className="muted small">Optional. Without a plan you draw on an empty grid of the size below.</p>
      )}
      {editable && (
        <div className="row">
          <label className="btn">
            {img ? "Replace image" : "Upload PNG / JPEG"}
            <input type="file" accept="image/png,image/jpeg" hidden disabled={busy}
              onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
          </label>
          {img && <button className="btn ghost" disabled={busy} onClick={() => run(() => api.del(`/api/setup/layouts/${layout.id}/map-image`), "Image removed")}>Remove</button>}
        </div>
      )}

      {img && editable && (
        <div className="callout">
          <strong>Set the scale</strong>
          <p className="small">Click two points on the plan whose real distance you know (for example both ends of a 20 m wall), then type that distance.</p>
          {scalePoints === null ? (
            <button className="btn primary" onClick={() => setScalePoints([])}>Pick two points</button>
          ) : (
            <>
              <p className="small">Points picked: {scalePoints.length} of 2</p>
              <label className="field inline">
                <span>Real distance (m)</span>
                <input type="number" min={0.1} step={0.1} value={distance} onChange={(e) => setDistance(e.target.value)} />
              </label>
              <div className="row">
                <button className="btn primary" disabled={scalePoints.length < 2 || !(Number(distance) > 0) || busy} onClick={applyScale}>Apply scale</button>
                <button className="btn ghost" onClick={() => setScalePoints(null)}>Cancel</button>
              </div>
            </>
          )}
        </div>
      )}

      <h3>Size and grid</h3>
      <div className="grid2">
        <label className="field">
          <span>Width (m)</span>
          <input type="number" min={1} value={size.w} disabled={!editable || !!(img && layout.meters_per_px)}
            onChange={(e) => setSize({ ...size, w: e.target.value })}
            onBlur={() => Number(size.w) !== layout.width_m && patch({ width_m: Number(size.w) })} />
        </label>
        <label className="field">
          <span>Height (m)</span>
          <input type="number" min={1} value={size.h} disabled={!editable || !!(img && layout.meters_per_px)}
            onChange={(e) => setSize({ ...size, h: e.target.value })}
            onBlur={() => Number(size.h) !== layout.height_m && patch({ height_m: Number(size.h) })} />
        </label>
      </div>
      <label className="field">
        <span>Grid size (path planning and snapping)</span>
        <select value={layout.grid_size_m} disabled={!editable} onChange={(e) => patch({ grid_size_m: Number(e.target.value) })}>
          {[0.25, 0.5, 1].map((g) => <option key={g} value={g}>{g} m</option>)}
        </select>
      </label>
      <p className="muted small">The origin (0, 0) is the top-left corner of the plan; x grows to the right and y downward, in meters.</p>
    </div>
  );
}
