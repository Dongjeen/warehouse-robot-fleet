import { useMemo, useState } from "react";
import { api } from "../../api";
import type { StepProps } from "../SetupPage";
import type { Slot } from "../types";

interface Props extends StepProps {
  slots: Slot[];
  selectedId: number | null;
  onSelect: (id: number | null) => void;
}

interface ImportResult {
  applied: number;
  errors: { line: number; error: string }[];
  error_count: number;
  unmapped: number;
}

const CODE_RE = /^[A-Z]-\d{2}-\d{2}$/;

/** Step 3: give every rack slot its WMS location code (by hand, CSV, or from the rack letter). */
export function LocationsStep({ layout, editable, reload, notify, slots, selectedId, onSelect }: Props) {
  const racks = (layout.zones ?? []).filter((z) => z.type === "rack");
  const rack = racks.find((r) => r.id === selectedId) ?? racks[0] ?? null;
  const [csv, setCsv] = useState("");
  const [result, setResult] = useState<ImportResult | null>(null);
  const [busy, setBusy] = useState(false);
  const mapped = slots.filter((s) => s.code).length;

  const perRack = useMemo(() => {
    const m: Record<string, { total: number; mapped: number }> = {};
    for (const s of slots) {
      m[s.rack_key] ??= { total: 0, mapped: 0 };
      m[s.rack_key].total++;
      if (s.code) m[s.rack_key].mapped++;
    }
    return m;
  }, [slots]);

  const run = async (fn: () => Promise<unknown>, ok?: (r: never) => string) => {
    setBusy(true);
    try {
      const r = await fn();
      await reload();
      if (ok) notify(ok(r as never));
    } catch (e) {
      notify((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const importCsv = (text: string, replace: boolean) =>
    run(async () => {
      const r = await api.raw<ImportResult>("POST", `/api/setup/layouts/${layout.id}/locations/import?replace=${replace}`, text, "text/csv");
      setResult(r);
      return r;
    }, (r: ImportResult) => `${r.applied} codes imported${r.error_count ? `, ${r.error_count} rows skipped` : ""}`);

  const setCode = (slot: Slot, value: string) => {
    const code = value.trim().toUpperCase();
    if (code === (slot.code ?? "")) return;
    if (code && !CODE_RE.test(code)) {
      notify(`${code} is not a valid code (expected like A-03-02)`, "error");
      reload();
      return;
    }
    run(() => api.put(`/api/setup/slots/${slot.id}/location`, { code: code || null }));
  };

  const rackSlots = rack ? slots.filter((s) => s.rack_key === rack.key) : [];
  const levels = rack?.levels ?? 0;
  const bays = rack?.bays ?? 0;
  const cell = (bay: number, level: number) => rackSlots.find((s) => s.bay === bay && s.level === level);

  return (
    <div className="step">
      <h2>3 · WMS locations</h2>
      <div className="progress"><div style={{ width: `${slots.length ? (mapped / slots.length) * 100 : 0}%` }} /></div>
      <p className="small"><strong>{mapped}</strong> of {slots.length} slots have a code{slots.length - mapped ? `, ${slots.length - mapped} still missing` : " — all mapped"}.</p>

      {editable && (
        <div className="row wrap">
          <button className="btn" disabled={busy} onClick={() => run(() => api.post(`/api/setup/layouts/${layout.id}/locations/autofill`),
            (r: { filled: number; skipped: string[] }) => `${r.filled} codes filled${r.skipped.length ? `, ${r.skipped.length} skipped` : ""}`)}>
            Fill empty from rack letters
          </button>
          <a className="btn ghost" href={`/api/setup/layouts/${layout.id}/locations.csv`}>Download CSV</a>
        </div>
      )}

      <h3>Racks</h3>
      <ul className="zone-list">
        {racks.map((r) => (
          <li key={r.id}>
            <button className={rack?.id === r.id ? "active" : ""} onClick={() => onSelect(r.id)}>
              <strong>{r.key}</strong> <span className="muted">{r.name}</span>
              <span className={`count ${perRack[r.key]?.mapped === perRack[r.key]?.total ? "done" : ""}`}>
                {perRack[r.key]?.mapped ?? 0}/{perRack[r.key]?.total ?? 0}
              </span>
            </button>
          </li>
        ))}
      </ul>

      {rack && (
        <>
          <h3>{rack.key} · bay × level</h3>
          <div className="slot-grid" style={{ gridTemplateColumns: `36px repeat(${bays}, minmax(64px, 1fr))` }}>
            <span />
            {Array.from({ length: bays }, (_, b) => <span key={b} className="slot-head">Bay {b + 1}</span>)}
            {Array.from({ length: levels }, (_, i) => levels - i).map((lv) => (
              <Row key={lv} lv={lv} bays={bays} cell={cell} editable={editable} onSet={setCode} />
            ))}
          </div>
        </>
      )}

      {editable && (
        <>
          <h3>Import CSV</h3>
          <p className="muted small">Columns <code>location_code,rack,bay,level</code> with a header row. <code>rack</code> is the key (R-A) or name.</p>
          <textarea rows={5} value={csv} placeholder={"location_code,rack,bay,level\nA-01-01,R-A,1,1"} onChange={(e) => setCsv(e.target.value)} />
          <div className="row wrap">
            <label className="btn ghost">
              Choose file
              <input type="file" accept=".csv,text/csv" hidden onChange={async (e) => {
                const f = e.target.files?.[0];
                if (f) setCsv(await f.text());
              }} />
            </label>
            <button className="btn primary" disabled={!csv.trim() || busy} onClick={() => importCsv(csv, false)}>Import</button>
            <button className="btn ghost danger" disabled={!csv.trim() || busy}
              onClick={() => window.confirm("Remove every existing code in this draft, then import?") && importCsv(csv, true)}>Replace all</button>
          </div>
          {result && result.errors.length > 0 && (
            <ul className="error-list">
              {result.errors.map((e, i) => <li key={i}>Line {e.line}: {e.error}</li>)}
              {result.error_count > result.errors.length && <li>…and {result.error_count - result.errors.length} more</li>}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

function Row({ lv, bays, cell, editable, onSet }: {
  lv: number; bays: number; editable: boolean;
  cell: (bay: number, level: number) => Slot | undefined;
  onSet: (s: Slot, v: string) => void;
}) {
  return (
    <>
      <span className="slot-head">L{lv}</span>
      {Array.from({ length: bays }, (_, b) => {
        const s = cell(b + 1, lv);
        if (!s) return <span key={b} />;
        return (
          <input key={`${s.id}-${s.code}`} className={`slot-input ${s.code ? "" : "empty"}`} defaultValue={s.code ?? ""}
            disabled={!editable} placeholder="—" maxLength={7} aria-label={`${s.rack_key} bay ${s.bay} level ${s.level}`}
            onBlur={(e) => onSet(s, e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()} />
        );
      })}
    </>
  );
}
