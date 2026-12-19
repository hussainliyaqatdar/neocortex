// Typed access to the NeoCortex API. Same rules as the shared script: CSRF header, one sign-in retry.

export type Json = Record<string, unknown>;

export class ApiError extends Error {
  status: number;
  detail?: any;
  constructor(message: string, status: number, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export async function api<T = any>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  let r: Response;
  try {
    r = await fetch(path, {
      method: opts.method ?? (opts.body ? "POST" : "GET"),
      headers: { "content-type": "application/json", "x-nc-csrf": "1" },
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new ApiError("Cannot reach NeoCortex. Check your connection.", 0);
  }
  if (r.status === 401 && !path.startsWith("/api/auth/")) {
    location.reload();
    throw new ApiError("Please sign in again.", 401);
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = (data as any).detail;
    throw new ApiError(typeof d === "string" ? d : d?.message || `Request failed (${r.status})`, r.status, d);
  }
  return data as T;
}

export async function getText(path: string): Promise<string> {
  const r = await fetch(path, { headers: { "x-nc-csrf": "1" } });
  if (!r.ok) throw new ApiError(((await r.json().catch(() => ({}))) as any).detail || "That is not allowed.", r.status);
  return r.text();
}

/* ---- shapes ---- */
export type Verdict = "Supported" | "Partially supported" | "Not supported" | "Inconclusive" | "Answered" | "Cannot answer";
export type Confidence = "High" | "Medium" | "Low";
export const STOPPED = "Stopped by you."; // the server's text for a run the person stopped
export type RunStatus = "queued" | "running" | "done" | "failed";

export type RunEvent = { seq: number; t: number; type: string; [k: string]: any };

export type Claim = { text: string; value: number | null; query_id: string };
export type Report = {
  verdict: Verdict;
  confidence: Confidence;
  confidence_reasons: string[];
  headline: string;
  recommendation_summary: string;
  hypothesis_as_understood: string;
  access_gaps?: string[];
  sizing: {
    can_size: boolean;
    reason: string;
    unit_orders: { low: number; base: number; high: number } | null;
    unit_revenue: { low: number; base: number; high: number } | null;
    formula: string;
    assumptions: string[];
    claims: Claim[];
  };
  evidence: { source: string; title: string; claims: Claim[] }[];
  triangulation: { source: string; signal: string; stance: "supports" | "partly supports" | "silent" | "contradicts" }[];
  recommendations: { title: string; impact: string; effort: string; risks: string; validation: string }[];
  limitations: string[];
};
export type Verification = {
  passed: boolean;
  verified: number;
  total_claims: number;
  coverage: number;
  unverified: { text: string; problem: string }[];
};
export type Query = {
  id: string;
  kind: string;
  title: string;
  input: string;
  columns?: string[];
  rows: unknown[][];
  row_count?: number;
  truncated?: boolean;
  ms?: number;
  error?: string;
};
export type RunData = {
  id: string;
  hypothesis: string;
  status: RunStatus;
  created_at: string;
  llm_mode: string;
  model?: string;
  warehouse_name?: string;
  role: string;
  error: string | null;
  elapsed_s: number | null;
  report: Report | null;
  verification: Verification | null;
  queries: Record<string, Query>;
  usage: { requests: number; input_tokens: number; output_tokens: number };
  cost_usd_est: number | null;
  events: RunEvent[];
  event_count: number;
};
export type HistoryItem = {
  id: string;
  hypothesis: string;
  status: RunStatus;
  created_at: string;
  verdict: Verdict | null;
  llm_mode: string;
  owner: string | null;
  stopped: boolean;
};
export type Me = {
  user: { name: string; email: string; role: string; role_label: string; org: string | null; permissions: string[] };
  actions: { run: boolean; export: boolean };
  notes: string[];
  sources: { warehouse: boolean; calls: boolean; tickets: boolean; clickstream: boolean; recordings: boolean };
};
export type Warehouse = {
  id: string;
  name: string;
  label: string;
  primary: boolean;
  ready: boolean;
  problem: string;
  tables: number;
  suggestions: { tag: string; text: string }[];
};
export type Config = {
  llm_mode: "live" | "fake";
  model: string;
  suggestions: { tag: string; text: string }[];
  runs_today: number;
  max_runs_per_day: number;
  user: Me["user"] & { internal: boolean };
};
export type Rejection = { message: string; reason: string; suggestion?: string; category?: string };

declare global {
  interface Window {
    boot?: () => Promise<Config | null>;
  }
}
