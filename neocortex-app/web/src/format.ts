import { STOPPED, type Confidence, type Verdict } from "./api";

/** A run the person stopped is not a failure: the page says so in calmer words. */
export const isStopped = (r?: { status: string; error?: string | null }) => r?.status === "failed" && r.error === STOPPED;

export type Kind = "ok" | "info" | "warn" | "bad" | "gray" | "brass";
export const VERDICT_KIND: Record<Verdict, Kind> = {
  Supported: "ok",
  "Partially supported": "info",
  "Not supported": "bad",
  Inconclusive: "warn",
  Answered: "ok",
  "Cannot answer": "brass",
};
export const CONFIDENCE_KIND: Record<Confidence, Kind> = { High: "ok", Medium: "info", Low: "warn" };

export const fmt = (n: unknown): string =>
  typeof n === "number" ? n.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(n ?? "");

export const clock = (ms: number): string => {
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
};

/** Server timestamps are UTC without a zone marker. */
export const utc = (iso: string): Date => new Date(iso.endsWith("Z") || /[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");

export const ago = (iso: string): string => {
  const s = (Date.now() - utc(iso).getTime()) / 1000;
  if (s < 90) return "Just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return utc(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
};

/** "Today", "Yesterday", "Earlier this week" ... for grouping the history list. */
export const bucket = (iso: string): string => {
  const d = utc(iso), now = new Date();
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  return diff <= 0 ? "Today" : diff === 1 ? "Yesterday" : diff < 7 ? "Previous 7 days" : "Older";
};
export const stamp = (iso: string): string => utc(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

export const isQuestion = (t: string) => /\?\s*$/.test(t.trim()) || /^(what|how|which|who|when|where|why|show|list|give|how many)\b/i.test(t.trim());
