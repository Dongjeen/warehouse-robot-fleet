import { useEffect, useState } from "react";
import { api } from "../../api";
import { ZONE_LABEL } from "../../components/ZoneShape";
import type { StepProps } from "../SetupPage";
import type { SetupZone, Side } from "../types";

interface Props extends StepProps {
  selectedId: number | null;
  onSelect: (id: number | null) => void;
}

const num = (v: string) => (v.trim() === "" ? NaN : Number(v));

/** Step 2: properties of the selected zone, and the list of all zones. */
export function ZonesStep({ layout, editable, reload, notify, selectedId, onSelect }: Props) {
  const zones = layout.zones ?? [];
  const zone = zones.find((z) => z.id === selectedId) ?? null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement).closest("input, select, textarea");
      if (!typing && editable && zone && (e.key === "Delete" || e.key === "Backspace")) remove(zone);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const save = async (z: SetupZone, patch: Record<string, unknown>) => {
    try {
      const r = await api.patch<{ codes_dropped: number }>(`/api/setup/zones/${z.id}`, patch);
      await reload();
      if (r.codes_dropped) notify(`${r.codes_dropped} WMS code(s) removed with the slots that no longer exist`, "error");
    } catch (e) {
      notify((e as Error).message, "error");
      await reload();
    }
  };

  const remove = async (z: SetupZone) => {
    if (!window.confirm(`Delete ${z.key}${z.type === "rack" ? " and its WMS codes" : ""}?`)) return;
    await api.del(`/api/setup/zones/${z.id}`);
    onSelect(null);
    await reload();
    notify(`${z.key} deleted`);
  };

  const counts = zones.reduce<Record<string, number>>((m, z) => ({ ...m, [z.type]: (m[z.type] ?? 0) + 1 }), {});
  return (
    <div className="step">
      <h2>2 · Zones</h2>
      {zone ? (
        <ZoneForm key={`${zone.id}-${JSON.stringify(zone)}`} zone={zone} editable={editable} onSave={(p) => save(zone, p)} onDelete={() => remove(zone)} />
      ) : (
        <p className="muted small">{editable ? "Pick a tool above the map and draw, or click a zone to edit it." : "Click a zone to see its details."}</p>
      )}
      <h3>All zones</h3>
      <p className="muted small">
        {(["rack", "pickup", "dropoff", "charger", "no_go"] as const).map((t) => `${counts[t] ?? 0} ${ZONE_LABEL[t].toLowerCase()}`).join(" · ")}
      </p>
      <ul className="zone-list">
        {zones.map((z) => (
          <li key={z.id}>
            <button className={z.id === selectedId ? "active" : ""} onClick={() => onSelect(z.id)}>
              <i className={`sw ${z.type === "no_go" ? "nogo" : z.type}`} /> <strong>{z.key}</strong> <span className="muted">{z.name}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ZoneForm({ zone, editable, onSave, onDelete }: { zone: SetupZone; editable: boolean; onSave: (p: Record<string, unknown>) => void; onDelete: () => void }) {
  const [f, setF] = useState({
    key: zone.key, name: zone.name,
    x: String(zone.rect?.[0] ?? ""), y: String(zone.rect?.[1] ?? ""), w: String(zone.rect?.[2] ?? ""), h: String(zone.rect?.[3] ?? ""),
    heading: String(zone.heading_deg ?? 0), bays: String(zone.bays ?? ""), levels: String(zone.levels ?? ""),
    side: zone.access_side ?? "south", prefix: zone.code_prefix ?? "",
  });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  const submit = () => {
    const p: Record<string, unknown> = {};
    if (f.key !== zone.key) p.key = f.key;
    if (f.name !== zone.name) p.name = f.name;
    if (zone.rect) {
      const rect = [num(f.x), num(f.y), num(f.w), num(f.h)];
      if (rect.some((v) => Number.isNaN(v))) return;
      if (rect.join() !== zone.rect.join()) p.rect = rect;
    }
    if (zone.type !== "rack" && zone.type !== "no_go" && num(f.heading) !== zone.heading_deg) p.heading_deg = num(f.heading);
    if (zone.type === "rack") {
      if (num(f.bays) !== zone.bays) p.bays = num(f.bays);
      if (num(f.levels) !== zone.levels) p.levels = num(f.levels);
      if (f.side !== zone.access_side) p.access_side = f.side;
      if (f.prefix.toUpperCase() !== zone.code_prefix) p.code_prefix = f.prefix.toUpperCase() || null;
    }
    if (Object.keys(p).length) onSave(p);
  };

  return (
    <form className="zone-form" onSubmit={(e) => { e.preventDefault(); submit(); }} onBlur={submit}>
      <div className="zone-form-head">
        <span className={`badge ${zone.type}`}>{ZONE_LABEL[zone.type]}</span>
        {editable && <button type="button" className="btn ghost danger" onClick={onDelete}>Delete</button>}
      </div>
      <fieldset disabled={!editable}>
        <div className="grid2">
          <label className="field"><span>Key</span><input value={f.key} onChange={set("key")} maxLength={32} /></label>
          <label className="field"><span>Name</span><input value={f.name} onChange={set("name")} maxLength={80} /></label>
        </div>
        {zone.rect ? (
          <div className="grid4">
            <label className="field"><span>x (m)</span><input type="number" step={0.1} value={f.x} onChange={set("x")} /></label>
            <label className="field"><span>y (m)</span><input type="number" step={0.1} value={f.y} onChange={set("y")} /></label>
            <label className="field"><span>width</span><input type="number" step={0.1} min={0.1} value={f.w} onChange={set("w")} /></label>
            <label className="field"><span>height</span><input type="number" step={0.1} min={0.1} value={f.h} onChange={set("h")} /></label>
          </div>
        ) : (
          <p className="muted small">Polygon with {zone.points?.length} corners: {zone.points?.map((p) => `(${p[0]}, ${p[1]})`).join(" ")}</p>
        )}
        {(zone.type === "charger" || zone.type === "pickup" || zone.type === "dropoff") && (
          <label className="field"><span>Robot heading when parked (°, 0 = +x)</span>
            <input type="number" min={0} max={359} value={f.heading} onChange={set("heading")} /></label>
        )}
        {zone.type === "rack" && (
          <>
            <div className="grid2">
              <label className="field"><span>Bays (along the rack)</span><input type="number" min={1} max={99} value={f.bays} onChange={set("bays")} /></label>
              <label className="field"><span>Levels (height)</span><input type="number" min={1} max={20} value={f.levels} onChange={set("levels")} /></label>
              <label className="field"><span>Robots pick from</span>
                <select value={f.side} onChange={(e) => setF({ ...f, side: e.target.value as Side })}>
                  {["north", "south", "east", "west"].map((s) => <option key={s} value={s}>{s} side</option>)}
                </select>
              </label>
              <label className="field"><span>WMS code letter</span><input value={f.prefix} maxLength={1} onChange={set("prefix")} /></label>
            </div>
            <p className="muted small">{(zone.bays ?? 0) * (zone.levels ?? 0)} slots. Codes look like {zone.code_prefix}-01-01 (letter-bay-level).</p>
          </>
        )}
      </fieldset>
    </form>
  );
}
