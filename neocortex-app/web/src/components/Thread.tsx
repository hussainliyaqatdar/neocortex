import { useEffect, useState, type FC, type ReactNode } from "react";
import { AuiIf, ComposerPrimitive, MessagePrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import remarkGfm from "remark-gfm";
import { AlertTriangle, ArrowDown, ArrowUp, Check, ChevronDown, ChevronRight, Copy, Database, Download, RotateCcw, Square, X } from "lucide-react";
import type { Config, Me } from "../api";
import { stagesOf, type Stage, type StepArgs, type StepResult } from "../convert";
import { useApp } from "../ctx";
import { copyReport, downloadReport } from "../export";
import { CONFIDENCE_KIND, VERDICT_KIND, clock, fmt, isQuestion, isStopped } from "../format";
import { actions, useStore } from "../store";
import { Pill, Spinner } from "./ui";

/* ================================================================ thread */
export const ThreadView: FC<{ cfg: Config; me: Me | null; canRun: boolean }> = ({ cfg, me, canRun }) => (
  <ThreadPrimitive.Root className="nc-thread">
    <DraftRestore />
    <ThreadPrimitive.Viewport className="nc-viewport" turnAnchor="bottom">
      <div className="nc-col">
        <AuiIf condition={(s) => s.thread.messages.length === 0}>
          <Welcome cfg={cfg} canRun={canRun} />
        </AuiIf>
        <ThreadPrimitive.Messages>{() => <Message />}</ThreadPrimitive.Messages>
      </div>
      <ThreadPrimitive.ViewportFooter className="nc-footer">
        <ThreadPrimitive.ScrollToBottom className="nc-scrolldown" aria-label="Scroll to latest">
          <ArrowDown size={16} />
        </ThreadPrimitive.ScrollToBottom>
        <Composer me={me} canRun={canRun} />
      </ThreadPrimitive.ViewportFooter>
    </ThreadPrimitive.Viewport>
  </ThreadPrimitive.Root>
);

/** After the input check refuses a message, or a notice asks for edits, the text goes back into the box. */
const DraftRestore: FC = () => {
  const draft = useStore((s) => s.draft);
  const aui = useAui();
  useEffect(() => {
    if (draft === null) return;
    const text = actions.takeDraft();
    if (text !== null) aui.composer().setText(text);
  }, [draft, aui]);
  return null;
};

/* ================================================================ welcome */

const Welcome: FC<{ cfg: Config; canRun: boolean }> = ({ cfg, canRun }) => {
  const aui = useAui();
  const warehouses = useStore((s) => s.warehouses);
  const picked = useStore((s) => s.warehouse);
  const current = warehouses?.find((w) => w.id === picked);
  // starter questions are written from the warehouse that is picked, so they change with it
  const items = current ? current.suggestions : warehouses === null ? cfg.suggestions : [];
  return (
    <section className="nc-welcome">
      <h1>What would you like to find out?</h1>
      <p>Ask a question about your data, or state a hypothesis to test. NeoCortex plans the work, queries {current ? <b>{current.name}</b> : "your warehouse"}, and links every number in the answer to the query behind it.</p>
      {items.length > 0 && <h2>{current ? `Try one of these on ${current.name}` : "Try one of these"}</h2>}
      <ul className="nc-examples">
        {items.map((e) => (
          <li key={e.text}>
            <button className="nc-ex" disabled={!canRun} onClick={() => aui.composer().setText(e.text)}>
              <span className="k">{e.tag}</span>
              <span className="q">{e.text}</span>
              <ArrowUp size={15} className="go" />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
};

/* ================================================================ composer */
/** Which connected warehouse the next question is asked of. */
const WarehousePicker: FC<{ me: Me | null }> = ({ me }) => {
  const warehouses = useStore((s) => s.warehouses);
  const picked = useStore((s) => s.warehouse);
  if (warehouses === null) return <div className="nc-chips" />;
  if (warehouses.length === 0) {
    const admin = !!me?.user.permissions.includes("manage_connectors");
    return (
      <div className="nc-chips" aria-label="Warehouse">
        <span className="lead">No warehouse is connected.</span>
        {admin ? <a href="/admin#connectors">Connect one</a> : <span>Ask an admin to connect one.</span>}
      </div>
    );
  }
  const current = warehouses.find((w) => w.id === picked) ?? warehouses[0];
  return (
    <div className="nc-chips nc-wh" aria-label="Warehouse">
      <label className="nc-whpick" title={current.problem || `Questions are asked of ${current.name}`}>
        <Database size={13} aria-hidden="true" />
        <span className="lead">Warehouse</span>
        <select aria-label="Warehouse to analyse" value={current.id} onChange={(e) => actions.selectWarehouse(e.target.value)} disabled={warehouses.length < 2}>
          {warehouses.map((w) => (
            <option key={w.id} value={w.id} disabled={!w.ready}>{w.name}{w.ready ? "" : " (unavailable)"}</option>
          ))}
        </select>
        {warehouses.length > 1 && <ChevronDown size={13} aria-hidden="true" className="chev" />}
      </label>
      {current.problem && <span className="nc-whwarn">{current.problem}</span>}
    </div>
  );
};

/* ================================================================ composer */
const Composer: FC<{ me: Me | null; canRun: boolean }> = ({ me, canRun }) => {
  const rejection = useStore((s) => s.rejection);
  const notice = useStore((s) => s.notice);
  const running = useStore((s) => s.thread.some((id) => ["queued", "running", "loading"].includes(s.runs[id]?.status)));
  const aui = useAui();

  return (
    <ComposerPrimitive.Root className="nc-composer" onChange={() => actions.clearRejection()}>
      {rejection && (
        <div className="nc-reject" role="alert">
          <AlertTriangle size={16} />
          <div>
            <b>{rejection.message}</b>
            <p>{rejection.reason}</p>
            {rejection.suggestion && (
              <div className="sugg">
                <span>Try: {rejection.suggestion}</span>
                <button type="button" onClick={() => { aui.composer().setText(rejection.suggestion!); actions.clearRejection(); }}>Use this</button>
              </div>
            )}
          </div>
          <button type="button" className="x" aria-label="Dismiss" onClick={() => actions.clearRejection()}><X size={14} /></button>
        </div>
      )}
      {notice && !rejection && (
        <div className="nc-reject nc-reject--soft" role="alert">
          <AlertTriangle size={16} />
          <div><b>{notice}</b></div>
          <button type="button" className="x" aria-label="Dismiss" onClick={() => actions.clearRejection()}><X size={14} /></button>
        </div>
      )}
      <div className={`nc-box ${canRun ? "" : "is-off"}`}>
        <ComposerPrimitive.Input
          className="nc-input"
          rows={1}
          maxRows={8}
          maxLength={1000}
          disabled={!canRun}
          autoFocus
          aria-label="Your question or hypothesis"
          placeholder={canRun ? (running ? "Draft your next question while this one runs…" : "Ask about your data, or describe a hypothesis to test…") : "Your account can read reports but cannot start analyses."}
        />
        <div className="nc-actions">
          <WarehousePicker me={me} />
          <AuiIf condition={(s) => !s.thread.isRunning}>
            <ComposerPrimitive.Send className="nc-send" aria-label="Start analysis"><ArrowUp size={17} /></ComposerPrimitive.Send>
          </AuiIf>
          <AuiIf condition={(s) => s.thread.isRunning}>
            <ComposerPrimitive.Cancel className="nc-send is-stop" aria-label="Stop the analysis" title="Stop the analysis"><Square size={12} fill="currentColor" /></ComposerPrimitive.Cancel>
          </AuiIf>
        </div>
      </div>
      <p className="nc-hint">
        {running ? "Working. Stop it any time, nothing already queried is lost." : "Enter to send, Shift+Enter for a new line. Personal data is redacted before it reaches the model."}
      </p>
    </ComposerPrimitive.Root>
  );
};

/* ================================================================ messages */
const Message: FC = () => {
  const role = useAuiState((s) => s.message.role);
  return role === "user" ? <UserMessage /> : <AssistantMessage />;
};

const UserMessage: FC = () => (
  <MessagePrimitive.Root className="nc-u">
    <div className="bubble"><MessagePrimitive.Parts /></div>
  </MessagePrimitive.Root>
);

type GroupFn = (part: { type: string; toolName?: string }) => readonly string[];
const groupBy: GroupFn = (part) => (part.type === "tool-call" && part.toolName === "step" ? ["group-activity"] : []);

const AssistantMessage: FC = () => {
  const runId = useAuiState((s) => (s.message.metadata as any)?.custom?.runId as string);
  const run = useStore((s) => s.runs[runId]);
  return (
    <MessagePrimitive.Root className="nc-a">
      <div className="body">
        {run && <RunHeader runId={runId} />}
        <MessagePrimitive.GroupedParts groupBy={groupBy as never}>
          {({ part, children }) => {
            switch (part.type) {
              case "group-activity":
                return <ActivityGroup running={part.status.type === "running"} count={part.indices.length}>{children}</ActivityGroup>;
              case "text":
                return <div className="nc-answer"><MarkdownTextPrimitive remarkPlugins={[remarkGfm]} className="nc-md" /></div>;
              case "tool-call":
                return part.toolName === "report" ? <ReportCard runId={runId} /> : <StepRow {...(part as any)} />;
              default:
                return null;
            }
          }}
        </MessagePrimitive.GroupedParts>
        {run?.status === "failed" && (isStopped(run) ? <Stopped runId={runId} /> : <Failure runId={runId} />)}
      </div>
    </MessagePrimitive.Root>
  );
};

/* ---------------------------------------------------------------- the pipeline, always visible */
const RunHeader: FC<{ runId: string }> = ({ runId }) => {
  const run = useStore((s) => s.runs[runId]);
  const [, tick] = useState(0);
  const live = run.status === "queued" || run.status === "running";
  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [live]);
  if (run.status === "loading") return <div className="nc-run"><div className="nc-skel" /></div>;
  if (run.status === "done") return null; // a finished run collapses into the one-line summary above its answer
  const { stages, now } = stagesOf(run);
  const elapsed = run.data?.elapsed_s != null && !live ? run.data.elapsed_s * 1000 : Date.now() - run.startedAt;
  const stopped = isStopped(run);
  return (
    <div className={`nc-run nc-run--${stopped ? "stopped" : run.status}`}>
      <ol className="nc-stages" aria-label="Progress">
        {stages.map((s) => <StageNode key={s.key} stage={s} />)}
      </ol>
      <div className="nc-nowline">
        <span className="now" role="status">
          {live ? <Spinner size={12} /> : <AlertTriangle size={14} />}
          {run.stopping && live ? "Stopping…" : live ? `${now}…` : stopped ? "Stopped by you" : "Did not finish"}
        </span>
        <span className="time">{clock(elapsed)}</span>
        {live && (
          <button className="stop" disabled={run.stopping} onClick={() => actions.cancel(runId)}>
            <Square size={10} fill="currentColor" /> Stop
          </button>
        )}
      </div>
    </div>
  );
};

const StageNode: FC<{ stage: Stage }> = ({ stage }) => (
  <li className={`nc-stage is-${stage.state}`} aria-current={stage.state === "active" ? "step" : undefined} title={stage.hint}>
    <span className="mark">
      {stage.state === "done" ? <Check size={10} strokeWidth={3.5} /> : stage.state === "failed" || stage.state === "stopped" ? <X size={10} strokeWidth={3.5} /> : null}
    </span>
    <span className="lbl">{stage.label}</span>
  </li>
);

/* ---------------------------------------------------------------- the steps taken */
const ActivityGroup: FC<{ running: boolean; count: number; children: ReactNode }> = ({ running, count, children }) => {
  const [touched, setTouched] = useState<boolean | null>(null);
  const runId = useAuiState((s) => (s.message.metadata as any)?.custom?.runId as string);
  const run = useStore((s) => s.runs[runId]);
  const done = run?.status === "done";
  const open = touched ?? running;
  const secs = run?.data?.elapsed_s;
  return (
    <section className={`nc-activity ${open ? "is-open" : ""} ${done ? "is-done" : ""}`}>
      <button className="head" onClick={() => setTouched(!open)} aria-expanded={open}>
        <ChevronRight size={15} className="chev" />
        {done && <Check size={14} className="ok" />}
        <span>{running ? "Working through the steps" : done ? `Completed${secs != null ? ` in ${clock(secs * 1000)}` : ""}` : "Steps taken"}</span>
        <span className="count">{count} steps{done ? ", every number verified against its query" : ""}</span>
      </button>
      {open && <ul className="steps">{children}</ul>}
    </section>
  );
};

const StepRow: FC<{ args: StepArgs; result?: StepResult & { done?: boolean }; isError?: boolean; status: { type: string } }> = ({ args, result, isError, status }) => {
  const msgRunning = useAuiState((s) => s.message.status?.type === "running");
  const runId = useAuiState((s) => (s.message.metadata as any)?.custom?.runId as string);
  const finished = useStore((s) => s.runs[runId]?.status === "done");
  const pending = result === undefined && msgRunning && status.type !== "complete";
  const canOpen = args.kind === "tool" && args.qid && finished;
  const Row = canOpen ? "button" : "div";
  return (
    <li className={`nc-step nc-step--${args.kind} ${isError ? "is-error" : ""}`}>
      <Row className="row" {...(canOpen ? { onClick: () => actions.openPanel(runId, "evidence", args.qid) } : {})}>
        <span className="ic">{pending ? <Spinner size={11} /> : isError ? <X size={12} strokeWidth={3} /> : args.kind === "phase" ? <i className="ph" /> : <Check size={12} strokeWidth={3} />}</span>
        {args.kind === "tool" && args.tool && <span className="tool">{args.tool}</span>}
        {args.qid && <span className="qid">{args.qid}</span>}
        <span className="lbl">{args.label}</span>
        <span className="meta">
          {result?.rows != null && `${fmt(result.rows)} rows`}
          {result?.ms ? `${result.rows != null ? ", " : ""}${result.ms} ms` : ""}
          {args.kind === "verify" && result ? `${result.verified} of ${result.total} claims match` : ""}
          {isError && result?.detail && args.kind === "tool" ? result.detail : ""}
        </span>
      </Row>
    </li>
  );
};

/* ---------------------------------------------------------------- the outcome */
const ReportCard: FC<{ runId: string }> = ({ runId }) => {
  const { canExport } = useApp();
  const run = useStore((s) => s.runs[runId]);
  const [copied, setCopied] = useState(false);
  const d = run?.data;
  const r = d?.report;
  if (!d || !r || !d.verification) return null;
  const v = d.verification;
  const isQ = r.verdict === "Answered" || r.verdict === "Cannot answer";
  return (
    <div className="nc-report-card">
      <button className="main" onClick={() => actions.openPanel(runId, "report")}>
        <span className="txt">
          <span className="eyebrow">{isQ ? "Answer and evidence" : "Hypothesis report"}</span>
          <span className="pills">
            <Pill kind={VERDICT_KIND[r.verdict]}>{r.verdict}</Pill>
            <Pill kind={CONFIDENCE_KIND[r.confidence]}>{r.confidence} confidence</Pill>
            <Pill kind={v.passed ? "ok" : "warn"}>{v.verified} of {v.total_claims} numbers verified</Pill>
          </span>
        </span>
        <span className="go">Open report <ChevronRight size={15} /></span>
      </button>
      <div className="meta">
        <span>{d.usage.requests} model calls{d.cost_usd_est != null ? `, est. $${d.cost_usd_est}` : ""}</span>
        <span>{Object.keys(d.queries ?? {}).length} queries run</span>
        {canExport && (
          <span className="acts">
            <button onClick={async () => { await copyReport(runId); setCopied(true); setTimeout(() => setCopied(false), 1400); }}>
              {copied ? <Check size={13} /> : <Copy size={13} />} {copied ? "Copied" : "Copy"}
            </button>
            <button onClick={() => downloadReport(runId)}><Download size={13} /> Download</button>
          </span>
        )}
      </div>
    </div>
  );
};

const Stopped: FC<{ runId: string }> = ({ runId }) => {
  const run = useStore((s) => s.runs[runId]);
  const aui = useAui();
  return (
    <div className="nc-callout">
      <div>
        <b>You stopped this analysis.</b>
        <p>No report was written. Queries that already ran are kept in the audit trail.</p>
      </div>
      <div className="acts">
        <button onClick={() => aui.thread().append({ role: "user", content: [{ type: "text", text: run.question }] })}><RotateCcw size={13} /> Run again</button>
        <button onClick={() => actions.openPanel(runId, "audit")}>View audit trail</button>
      </div>
    </div>
  );
};

const Failure: FC<{ runId: string }> = ({ runId }) => {
  const run = useStore((s) => s.runs[runId]);
  const aui = useAui();
  return (
    <div className="nc-callout nc-callout--bad" role="alert">
      <div>
        <b>The analysis did not finish.</b>
        <p>{run.error || "Something went wrong before a report could be written."}</p>
      </div>
      <div className="acts">
        <button onClick={() => aui.thread().append({ role: "user", content: [{ type: "text", text: run.question }] })}><RotateCcw size={13} /> Try again</button>
        <button onClick={() => actions.openPanel(runId, "audit")}>View audit trail</button>
      </div>
    </div>
  );
};

export { isQuestion };
