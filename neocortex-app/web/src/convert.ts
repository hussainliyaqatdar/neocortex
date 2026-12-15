// Turns a run (the events the server emits) into assistant-ui messages, and into the stage tracker's state.
import type { ThreadMessageLike } from "@assistant-ui/react";
import type { RunEvent } from "./api";
import type { RunState } from "./store";
import { isStopped } from "./format";

export const PHASE: Record<string, string> = {
  Planner: "Planning the test",
  "Lead analyst": "Choosing specialists",
  "Data analyst": "Querying the warehouse",
  Transactions: "Looking at orders",
  Usage: "Looking at product usage",
  "Support and feedback": "Reading tickets and feedback",
  Calls: "Searching call notes",
  Sizing: "Sizing the opportunity",
  Writer: "Writing the report",
};

/* ---------------------------------------------------------------- stage tracker */
export type StageKey = "plan" | "investigate" | "write" | "verify";
export type StageState = "pending" | "active" | "done" | "failed" | "stopped";
export type Stage = { key: StageKey; label: string; hint: string; state: StageState };

const STAGE_DEF: { key: StageKey; label: string; hint: string }[] = [
  { key: "plan", label: "Plan", hint: "Turning your question into a testable plan" },
  { key: "investigate", label: "Investigate", hint: "Specialists are querying your sources" },
  { key: "write", label: "Write", hint: "Drafting the report from the findings" },
  { key: "verify", label: "Verify", hint: "Checking every number against its source" },
];

export function stagesOf(run: Pick<RunState, "events" | "status">): { stages: Stage[]; now: string } {
  const st: Record<StageKey, StageState> = { plan: "pending", investigate: "pending", write: "pending", verify: "pending" };
  let now = run.status === "queued" ? "Waiting for a free analyst" : "Starting";
  for (const e of run.events) {
    if (e.type === "agent") {
      const name = String(e.name);
      const key: StageKey = name === "Planner" ? "plan" : name === "Writer" ? "write" : "investigate";
      if (e.status === "start") {
        if (key === "plan") st.plan = "active";
        if (key === "investigate") {
          st.plan = "done";
          st.investigate = "active";
        }
        if (key === "write") {
          st.plan = "done";
          st.investigate = "done";
          st.write = "active";
          st.verify = "pending";
        }
        now = PHASE[name] ?? name;
      } else if (key === "write") {
        st.write = "done";
        st.verify = "active";
        now = "Checking every number against its source";
      } else if (key === "plan") {
        st.plan = "done";
      }
    } else if (e.type === "spec") {
      st.plan = "done";
    } else if (e.type === "verify") {
      st.verify = e.passed ? "done" : "failed";
      st.write = st.write === "active" ? "done" : st.write;
    }
  }
  if (run.status === "done") {
    (Object.keys(st) as StageKey[]).forEach((k) => (st[k] = st[k] === "failed" ? "failed" : "done"));
    now = "Finished";
  }
  if (run.status === "failed") {
    const active = (Object.keys(st) as StageKey[]).find((k) => st[k] === "active") ?? (Object.keys(st) as StageKey[]).find((k) => st[k] === "pending");
    if (active) st[active] = isStopped(run) ? "stopped" : "failed";
    now = isStopped(run) ? "Stopped by you" : "Stopped";
  }
  return { stages: STAGE_DEF.map((d) => ({ ...d, state: st[d.key] })), now };
}

/* ---------------------------------------------------------------- steps */
export type StepArgs = { label: string; kind: "phase" | "tool" | "note" | "verify"; tool?: string; qid?: string; agent?: string };
export type StepResult = { rows?: number; ms?: number; detail?: string; passed?: boolean; verified?: number; total?: number };

type Part = ThreadMessageLike["content"] extends string | readonly (infer P)[] ? P : never;

const toolKind = (name: string) =>
  ({ run_sql: "SQL", search_call_notes: "Calls", run_python: "Python", run_code: "Code", query_usage: "Analytics", search_support_tickets: "Tickets", search_survey_feedback: "Surveys" })[name] ?? "";

export function stepsOf(events: RunEvent[]): Part[] {
  const parts: any[] = [];
  const open = new Map<string, any>();
  const done: Record<string, StepResult> = {};
  const phases: Record<string, any> = {};
  for (const e of events) {
    const id = `${e.type}-${e.seq}`;
    if (e.type === "agent") {
      const name = String(e.name);
      if (e.status === "start") {
        const p = { type: "tool-call", toolCallId: id, toolName: "step", args: { label: PHASE[name] ?? name, kind: "phase", agent: name } satisfies StepArgs, result: undefined };
        phases[name] = p;
        parts.push(p);
      } else if (phases[name]) {
        phases[name].result = { ...(phases[name].result ?? {}), done: true };
      }
    } else if (e.type === "spec") {
      const sources = (e.spec?.sources_needed ?? []).join(", ");
      parts.push({ type: "tool-call", toolCallId: id, toolName: "step", args: { label: `Structured the question${sources ? `. Sources: ${sources}` : ""}`, kind: "note" } satisfies StepArgs, result: {} });
    } else if (e.type === "tool") {
      const qid = e.id as string | undefined;
      if (e.status === "running" && qid) {
        const p = { type: "tool-call", toolCallId: id, toolName: "step", args: { label: e.label ?? e.name, kind: "tool", tool: toolKind(e.name), qid } satisfies StepArgs, result: undefined };
        open.set(qid, p);
        parts.push(p);
      } else if (qid && open.has(qid)) {
        const p = open.get(qid);
        p.result = { rows: e.rows, ms: e.ms, detail: e.detail } satisfies StepResult;
        if (e.status === "error") p.isError = true;
      } else {
        parts.push({
          type: "tool-call", toolCallId: id, toolName: "step", isError: e.status === "error",
          args: { label: e.label ?? e.name, kind: "tool", tool: toolKind(e.name), qid } satisfies StepArgs,
          result: { rows: e.rows, ms: e.ms, detail: e.detail } satisfies StepResult,
        });
      }
    } else if (e.type === "verify") {
      parts.push({
        type: "tool-call", toolCallId: id, toolName: "step", isError: !e.passed,
        args: { label: "Verified every number against its source", kind: "verify" } satisfies StepArgs,
        result: { passed: e.passed, verified: e.verified, total: e.total } satisfies StepResult,
      });
    } else if (e.type === "status" && e.message && !e.final && e.message !== "Run started") {
      parts.push({ type: "tool-call", toolCallId: id, toolName: "step", args: { label: e.message, kind: "note" } satisfies StepArgs, result: {} });
    } else if (e.type === "error") {
      parts.push({ type: "tool-call", toolCallId: id, toolName: "step", isError: true, args: { label: e.message, kind: "note" } satisfies StepArgs, result: { detail: e.message } });
    }
  }
  void done;
  // a phase is finished once the next phase starts or the run ends; the view decides from the message status
  return parts as Part[];
}

/* ---------------------------------------------------------------- messages */
export function messagesOf(runs: RunState[]): ThreadMessageLike[] {
  const out: ThreadMessageLike[] = [];
  for (const r of runs) {
    out.push({ id: `u-${r.id}`, role: "user", content: [{ type: "text", text: r.question || "…" }], createdAt: new Date(r.data?.created_at ? r.data.created_at + (r.data.created_at.endsWith("Z") ? "" : "Z") : r.startedAt) });
    const content: any[] = stepsOf(r.events);
    const report = r.data?.report;
    if (r.status === "done" && report) {
      content.push({ type: "text", text: `${report.headline}\n\n${report.recommendation_summary}` });
      content.push({ type: "tool-call", toolCallId: `report-${r.id}`, toolName: "report", args: { runId: r.id }, result: { runId: r.id } });
    }
    const running = r.status === "queued" || r.status === "running" || r.status === "loading";
    out.push({
      id: `a-${r.id}`,
      role: "assistant",
      content,
      status: running ? { type: "running" } : isStopped(r) ? { type: "incomplete", reason: "cancelled" } : r.status === "failed" ? { type: "incomplete", reason: "error", error: r.error ?? "The analysis did not finish." } : { type: "complete", reason: "stop" },
      metadata: { custom: { runId: r.id } },
    });
  }
  return out;
}
