// One small store for everything the page knows about analyses. It owns polling, so a run keeps updating even when
// the user opens another analysis. React reads it with useSyncExternalStore.
import { useSyncExternalStore } from "react";
import { api, ApiError, type HistoryItem, type RunData, type RunEvent, type Rejection, type Warehouse } from "./api";

export type RunState = {
  id: string;
  question: string;
  status: "loading" | "queued" | "running" | "done" | "failed";
  events: RunEvent[];
  data?: RunData;
  error?: string;
  stopping?: boolean;
  startedAt: number; // ms, client clock, adjusted by the server's event times
};

export type Snapshot = {
  runs: Record<string, RunState>;
  thread: string[]; // run ids shown in the page, oldest first
  history: HistoryItem[];
  historyScope: "mine" | "all";
  connection: "ok" | "retrying";
  rejection: Rejection | null;
  notice: string | null;
  draft: string | null; // text to put back in the composer after a refusal
  panel: { runId: string; tab: "report" | "evidence" | "audit"; focus?: string } | null;
  warehouses: Warehouse[] | null; // null until the first answer
  warehouse: string | null; // the one the next question is asked of
};

let snap: Snapshot = { runs: {}, thread: [], history: [], historyScope: "mine", connection: "ok", rejection: null, notice: null, draft: null, panel: null, warehouses: null, warehouse: null };
const PICK = "nc.warehouse";
const listeners = new Set<() => void>();
const timers = new Map<string, number>();

function set(patch: Partial<Snapshot>) {
  snap = { ...snap, ...patch };
  listeners.forEach((l) => l());
}
function patchRun(id: string, patch: Partial<RunState>) {
  const cur = snap.runs[id];
  if (!cur) return;
  set({ runs: { ...snap.runs, [id]: { ...cur, ...patch } } });
}

export const store = {
  subscribe(l: () => void) {
    listeners.add(l);
    return () => listeners.delete(l);
  },
  get: () => snap,
};
export const useStore = <T,>(sel: (s: Snapshot) => T): T => useSyncExternalStore(store.subscribe, () => sel(snap));

/* ---------------------------------------------------------------- polling */
function poll(id: string) {
  window.clearTimeout(timers.get(id));
  let fails = 0;
  const tick = async () => {
    const cur = snap.runs[id];
    if (!cur) return;
    try {
      const d = await api<RunData>(`/api/runs/${id}?after=${cur.events.length}`);
      const events = [...cur.events, ...d.events];
      const { events: _drop, ...rest } = d;
      const first = cur.events.length === 0 && events.length > 0 && d.status !== "done" && d.status !== "failed";
      patchRun(id, {
        events,
        data: { ...(cur.data ?? ({} as RunData)), ...rest, events: [] },
        status: d.status,
        error: d.error ?? undefined,
        question: d.hypothesis || cur.question,
        startedAt: first ? Date.now() - (events[events.length - 1]?.t ?? 0) * 1000 : cur.startedAt,
      });
      if (snap.connection !== "ok") set({ connection: "ok" });
      fails = 0;
      if (d.status === "done" || d.status === "failed") {
        timers.delete(id);
        void actions.loadHistory();
        return;
      }
    } catch (e) {
      fails += 1;
      if (e instanceof ApiError && e.status === 404) {
        patchRun(id, { status: "failed", error: "This analysis could not be found." });
        return;
      }
      if (fails >= 2) set({ connection: "retrying" });
    }
    timers.set(id, window.setTimeout(tick, Math.min(800 + fails * 700, 5000)));
  };
  void tick();
}

/* ---------------------------------------------------------------- actions */
export const actions = {
  async loadHistory(scope: "mine" | "all" = snap.historyScope) {
    try {
      const history = await api<HistoryItem[]>("/api/runs" + (scope === "all" ? "?scope=all" : ""));
      set({ history, historyScope: scope });
    } catch {
      /* the sidebar keeps its last list */
    }
  },

  /** The warehouses on offer. Keeps the person's last pick while it is still connected and ready. */
  async loadWarehouses() {
    try {
      const d = await api<{ warehouses: Warehouse[]; default: string | null }>("/api/warehouses");
      let saved: string | null = null;
      try { saved = localStorage.getItem(PICK); } catch { /* storage can be off */ }
      const ready = (id: string | null) => d.warehouses.some((w) => w.id === id && w.ready);
      const keep = ready(snap.warehouse) ? snap.warehouse : ready(saved) ? saved : d.default;
      set({ warehouses: d.warehouses, warehouse: keep });
    } catch {
      set({ warehouses: snap.warehouses ?? [] });
    }
  },
  selectWarehouse(id: string) {
    try { localStorage.setItem(PICK, id); } catch { /* ignore */ }
    set({ warehouse: id });
  },

  /** Start a new analysis. Returns a rejection when the input check turns the text away, so the page can explain. */
  async start(text: string): Promise<{ ok: true } | { ok: false; rejection?: Rejection; message?: string }> {
    set({ rejection: null, notice: null, draft: null });
    try {
      const { id } = await api<{ id: string }>("/api/runs", { method: "POST", body: { hypothesis: text, warehouse_id: snap.warehouse ?? undefined } });
      set({
        runs: { ...snap.runs, [id]: { id, question: text, status: "queued", events: [], startedAt: Date.now() } },
        thread: [...snap.thread, id],
      });
      location.hash = id;
      poll(id);
      void actions.loadHistory();
      return { ok: true };
    } catch (e) {
      const err = e as ApiError;
      if (err.detail?.code === "not_hypothesis") {
        const rejection: Rejection = { message: err.detail.message, reason: err.detail.reason, suggestion: err.detail.suggestion, category: err.detail.category };
        set({ rejection, draft: text });
        return { ok: false, rejection };
      }
      set({ notice: err.message, draft: text });
      return { ok: false, message: err.message };
    }
  },

  /** Ask the server to stop a running analysis. The next poll shows it as stopped. */
  async cancel(id: string) {
    patchRun(id, { stopping: true });
    try {
      await api("/api/runs/" + id + "/cancel", { method: "POST" });
    } catch (e) {
      patchRun(id, { stopping: false });
      set({ notice: (e as ApiError).message });
    }
  },

  /** Show one past (or still running) analysis on its own. */
  open(id: string) {
    const known = snap.runs[id];
    const item = snap.history.find((h) => h.id === id);
    if (!known) {
      set({ runs: { ...snap.runs, [id]: { id, question: item?.hypothesis ?? "", status: "loading", events: [], startedAt: Date.now() } } });
    }
    set({ thread: [id], rejection: null, notice: null, panel: null });
    location.hash = id;
    const st = snap.runs[id].status;
    if (!known || st === "loading" || st === "queued" || st === "running") poll(id);
  },

  reset() {
    set({ thread: [], rejection: null, notice: null, panel: null });
    history.replaceState(null, "", location.pathname);
  },
  clearRejection() {
    if (snap.rejection || snap.notice) set({ rejection: null, notice: null });
  },
  setNotice(notice: string | null, draft: string | null = null) {
    set({ notice, draft });
  },
  takeDraft(): string | null {
    const d = snap.draft;
    if (d !== null) set({ draft: null });
    return d;
  },
  openPanel(runId: string, tab: "report" | "evidence" | "audit" = "report", focus?: string) {
    set({ panel: { runId, tab, focus } });
  },
  closePanel() {
    if (snap.panel) set({ panel: null });
  },
};
