import { useEffect, useState } from "react";
import { PanelLeft, WifiOff, AlertTriangle, Square } from "lucide-react";
import type { Config } from "../api";
import { stagesOf } from "../convert";
import { clock, isQuestion, isStopped, stamp } from "../format";
import { useStore } from "../store";
import { Spinner } from "./ui";

/** The one place that always says what the system is doing: idle, working (with the current stage), done or stopped. */
export function Topbar({ onMenu }: { cfg: Config; onMenu: () => void }) {
  const thread = useStore((s) => s.thread);
  const runs = useStore((s) => s.runs);
  const connection = useStore((s) => s.connection);
  const last = thread.length ? runs[thread[thread.length - 1]] : undefined;
  const live = last && (last.status === "queued" || last.status === "running");
  const [, tick] = useState(0);
  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [live]);

  const { stages, now } = last ? stagesOf(last) : { stages: [], now: "" };
  const idx = stages.findIndex((s) => s.state === "active");
  const title = last?.question ? (isQuestion(last.question) ? "Question" : "Hypothesis test") : "New analysis";
  const when = last?.data?.created_at ? stamp(last.data.created_at) : "";

  let status: { cls: string; icon: React.ReactNode; text: string } | null;
  if (connection === "retrying") status = { cls: "warn", icon: <WifiOff size={14} />, text: "Reconnecting. Your analysis keeps running." };
  else if (live) status = { cls: "work", icon: <Spinner size={12} />, text: `${now}${idx >= 0 ? ` · step ${idx + 1} of ${stages.length}` : ""} · ${clock(Date.now() - last!.startedAt)}` };
  else if (last?.status === "done") status = null; // the thread already says "Completed in 2s"; saying it twice is noise
  else if (isStopped(last)) status = { cls: "warn", icon: <Square size={11} fill="currentColor" />, text: "Stopped by you" };
  else if (last?.status === "failed") status = { cls: "bad", icon: <AlertTriangle size={14} />, text: "Did not finish. See below." };
  else status = { cls: "idle", icon: <i className="nc-idle" />, text: "Ready" };

  return (
    <header className="nc-top">
      <button className="nc-icon" onClick={onMenu} aria-label="Toggle sidebar">
        <PanelLeft size={18} />
      </button>
      <div className="nc-title" title={last?.question}>
        {title}
        {when && <span className="when">{when}</span>}
        {last?.data?.warehouse_name && <span className="when">{last.data.warehouse_name}</span>}
      </div>
      <div className="nc-statuswrap" role="status" aria-live="polite">
        {status && (
          <div className={`nc-status nc-status--${status.cls}`}>
            {status.icon}
            <span>{status.text}</span>
          </div>
        )}
      </div>
    </header>
  );
}
