import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { ZONE_LABEL } from "../components/ZoneShape";
import type { Pt, Rect, ZoneType } from "../types";
import { SetupCanvas, type Tool } from "./SetupCanvas";
import { LocationsStep } from "./steps/LocationsStep";
import { MapStep } from "./steps/MapStep";
import { PublishStep } from "./steps/PublishStep";
import { RobotsStep } from "./steps/RobotsStep";
import { ZonesStep } from "./steps/ZonesStep";
import type { SetupLayout, SetupZone, Slot, StepId } from "./types";

const STEPS: { id: StepId; title: string; hint: string }[] = [
  { id: "map", title: "Floor plan", hint: "Upload a plan, set the scale" },
  { id: "zones", title: "Zones", hint: "Racks, stop points, no-go areas" },
  { id: "locations", title: "WMS locations", hint: "Map codes like A-03-02" },
  { id: "robots", title: "Robots", hint: "Register robots, get credentials" },
  { id: "publish", title: "Validate & publish", hint: "Checks, then send to robots" },
];

const TOOLS: Tool[] = ["select", "rack", "pickup", "dropoff", "charger", "no_go"];

export type Notify = (text: string, kind?: "ok" | "error") => void;

export interface StepProps {
  layout: SetupLayout;
  editable: boolean;
  reload: () => Promise<void>;
  notify: Notify;
}

/**
 * Commissioning screen. Every change goes into the one draft layout; the published
 * version stays untouched until step 5 publishes the draft as the next version.
 */
export function SetupPage({ setupTick }: { setupTick: number }) {
  const [layouts, setLayouts] = useState<SetupLayout[] | null>(null);
  const [layout, setLayout] = useState<SetupLayout | null>(null);
  const [step, setStep] = useState<StepId>("map");
  const [tool, setTool] = useState<Tool>("select");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [slots, setSlots] = useState<Slot[]>([]);
  const [scalePoints, setScalePoints] = useState<Pt[] | null>(null);
  const [toast, setToast] = useState<{ text: string; kind: "ok" | "error" } | null>(null);

  const notify: Notify = useCallback((text, kind = "ok") => {
    setToast({ text, kind });
    window.setTimeout(() => setToast((t) => (t?.text === text ? null : t)), kind === "error" ? 7000 : 3500);
  }, []);

  const reload = useCallback(async () => {
    const list = await api.get<SetupLayout[]>("/api/setup/layouts");
    setLayouts(list);
    const target = list.find((l) => l.status === "draft") ?? list.find((l) => l.status === "published") ?? null;
    if (!target) {
      setLayout(null);
      return;
    }
    const [detail, slotList] = await Promise.all([
      api.get<SetupLayout>(`/api/setup/layouts/${target.id}`),
      api.get<Slot[]>(`/api/setup/layouts/${target.id}/slots`),
    ]);
    setLayout(detail);
    setSlots(slotList);
  }, []);

  useEffect(() => {
    reload().catch((e) => notify(String(e.message ?? e), "error"));
  }, [reload, notify, setupTick]);

  const editable = layout?.status === "draft";
  const published = layouts?.find((l) => l.status === "published") ?? null;

  const startDraft = async (fromPublished: boolean) => {
    try {
      await api.post("/api/setup/layouts", { from_published: fromPublished, name: fromPublished ? undefined : "New warehouse" });
      await reload();
      notify(fromPublished ? `Draft started from v${published?.version}` : "Blank draft started");
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };

  const discardDraft = async () => {
    if (!layout || !editable || !window.confirm("Delete this draft? The published version is not affected.")) return;
    await api.del(`/api/setup/layouts/${layout.id}`);
    setSelectedId(null);
    await reload();
    notify("Draft deleted");
  };

  const createZone = async (type: ZoneType, geometry: { rect?: Rect; points?: Pt[] }) => {
    if (!layout) return;
    try {
      const z = await api.post<SetupZone>(`/api/setup/layouts/${layout.id}/zones`, { type, ...geometry });
      await reload();
      setSelectedId(z.id);
      setTool("select");
      notify(`${ZONE_LABEL[type]} ${z.key} added`);
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };

  const changeGeometry = async (zone: SetupZone, geometry: { rect?: Rect; points?: Pt[] }) => {
    try {
      const r = await api.patch<{ codes_dropped: number }>(`/api/setup/zones/${zone.id}`, geometry);
      await reload();
      if (r.codes_dropped) notify(`${r.codes_dropped} WMS code(s) removed with the slots that no longer exist`, "error");
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };

  const pickScale = (p: Pt) => setScalePoints((pts) => (pts && pts.length < 2 ? [...pts, p] : [p]));

  if (layouts === null) return <p className="muted">Loading setup…</p>;

  return (
    <div className="setup">
      <aside className="panel steps">
        <ol>
          {STEPS.map((s, i) => (
            <li key={s.id}>
              <button className={s.id === step ? "active" : ""} onClick={() => { setStep(s.id); setTool("select"); setScalePoints(null); }}>
                <span className="step-num">{i + 1}</span>
                <span>
                  <strong>{s.title}</strong>
                  <small>{s.hint}</small>
                </span>
              </button>
            </li>
          ))}
        </ol>
        <div className="draft-box">
          {layout ? (
            <>
              <span className={`badge ${layout.status}`}>{editable ? "Draft" : `Published v${layout.version}`}</span>
              <p className="muted small">
                {editable
                  ? layout.based_on_version ? `Based on v${layout.based_on_version}. Robots still use v${published?.version ?? "–"} until you publish.` : "New layout, not published yet."
                  : "Read-only. Start a draft to change it."}
              </p>
              {editable ? (
                <button className="btn ghost danger" onClick={discardDraft}>Delete draft</button>
              ) : (
                <button className="btn primary" onClick={() => startDraft(true)}>Start draft from v{layout.version}</button>
              )}
            </>
          ) : (
            <>
              <p className="muted small">Nothing yet.</p>
              <button className="btn primary" onClick={() => startDraft(false)}>Start a blank layout</button>
            </>
          )}
          {!editable && published && (
            <button className="btn ghost" onClick={() => startDraft(false)}>Start a blank layout</button>
          )}
        </div>
      </aside>

      <section className="panel canvas-panel">
        {layout ? (
          <>
            <div className="canvas-bar">
              {step === "zones" && editable ? (
                <div className="toolbar" role="toolbar" aria-label="Drawing tools">
                  {TOOLS.map((t) => (
                    <button key={t} className={`tool ${t} ${tool === t ? "active" : ""}`} onClick={() => setTool(t)}
                      title={t === "no_go" ? "Click points, double-click or Enter to finish" : undefined}>
                      {t === "select" ? "Select / move" : ZONE_LABEL[t]}
                    </button>
                  ))}
                </div>
              ) : (
                <span className="muted small">{layout.name} · {layout.width_m} × {layout.height_m} m · grid {layout.grid_size_m} m</span>
              )}
              <span className="muted small hint">
                {scalePoints ? `Click two points on the plan (${scalePoints.length}/2)`
                  : step === "zones" && editable ? tool === "select" ? "Drag to move, corner dot to resize"
                    : tool === "no_go" ? "Click corners · double-click to close · Esc cancels" : "Drag to draw, or click for a default size"
                    : step === "locations" ? "Dots: robot stop points (green = all levels mapped)" : ""}
              </span>
            </div>
            <SetupCanvas
              layout={layout}
              editable={editable && step === "zones"}
              tool={step === "zones" ? tool : "select"}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onCreate={createZone}
              onChangeGeometry={changeGeometry}
              slots={step === "locations" ? slots : undefined}
              scalePick={scalePoints ? { points: scalePoints, onPick: pickScale } : null}
            />
          </>
        ) : (
          <div className="empty">
            <h2>No layout yet</h2>
            <p className="muted">Start a blank layout to draw your warehouse.</p>
          </div>
        )}
      </section>

      <aside className="panel props">
        {layout && step === "map" && (
          <MapStep layout={layout} editable={editable} reload={reload} notify={notify}
            scalePoints={scalePoints} setScalePoints={setScalePoints} />
        )}
        {layout && step === "zones" && (
          <ZonesStep layout={layout} editable={editable} reload={reload} notify={notify}
            selectedId={selectedId} onSelect={setSelectedId} />
        )}
        {layout && step === "locations" && (
          <LocationsStep layout={layout} editable={editable} reload={reload} notify={notify}
            slots={slots} selectedId={selectedId} onSelect={setSelectedId} />
        )}
        {layout && step === "robots" && (
          <RobotsStep layout={layout} editable={editable} reload={reload} notify={notify} setupTick={setupTick} />
        )}
        {layout && step === "publish" && (
          <PublishStep layout={layout} editable={editable} reload={reload} notify={notify} setupTick={setupTick} />
        )}
      </aside>

      {toast && <div className={`toast ${toast.kind}`} role="status">{toast.text}</div>}
    </div>
  );
}
