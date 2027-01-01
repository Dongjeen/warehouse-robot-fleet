// Packaging lines (phase 8): what /api/lines returns.

export type Window = "shift" | "1h" | "8h" | "24h";
export type Category = "running" | "down" | "planned" | "no_data";

export interface LineLive {
  line_id: string;
  name: string;
  seen: boolean;
  online: boolean;
  category: Category;
  state: string | null; // PackML state
  mode?: string;
  reason_code?: number | null;
  reason_label?: string | null;
  stop_id?: number | null;
  since?: string | null;
  cur_speed_ppm?: number;
  rated_speed_ppm?: number;
  product?: string;
  work_order?: string | null;
  last_seen_at?: string;
}

export interface Oee {
  oee: number | null;
  availability: number | null;
  performance: number | null;
  performance_raw: number | null;
  quality: number | null;
  run_s: number;
  down_s: number;
  planned_s: number;
  no_data_s: number;
  planned_production_s: number;
  good: number;
  rejects: number;
  total: number;
  ideal: number;
  reject_pct: number | null;
  losses_s: { availability: number; performance: number; quality: number; productive: number };
}

export interface LineSummary {
  line: LineLive;
  oee: Oee;
  unclassified: number;
}

export interface LinesResponse {
  window: Window;
  start: string;
  end: string;
  plant_tz: string;
  lines: LineSummary[];
}

export interface Bucket {
  start: string;
  end: string;
  good: number;
  rejects: number;
  run_s: number;
  down_s: number;
  planned_s: number;
  oee: number | null;
  availability: number | null;
}

export interface Stop {
  id: number;
  category: Category;
  reason_code: number;
  label: string;
  plc_reason_code: number;
  plc_label: string | null;
  started_at: string;
  ended_at: string | null;
  duration_s: number;
  product: string | null;
  classified_by: string | null;
  classified_at: string | null;
  note: string | null;
}

export interface ParetoRow {
  reason_code: number;
  label: string;
  seconds: number;
  stops: number;
  cumulative_pct: number;
}

export interface LineDetail {
  window: Window;
  start: string;
  end: string;
  plant_tz: string;
  bucket_s: number;
  line: LineLive;
  oee: Oee;
  buckets: Bucket[];
  pareto: ParetoRow[];
  defects: Record<string, number>;
  data_from: string | null;
  stops: Stop[];
}

export interface Reason {
  code: number;
  label: string;
  category: "down" | "planned";
  group: "fault" | "material" | "changeover" | "planned" | "unknown";
}
