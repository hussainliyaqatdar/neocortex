import { useMemo, useState } from "react";
import { Plus, Search, Settings, LogOut, Lock } from "lucide-react";
import type { Config, RunStatus, Verdict } from "../api";
import { api } from "../api";
import { actions, useStore } from "../store";
import { ago, bucket } from "../format";
import { Logo, Spinner } from "./ui";

const dot = (status: RunStatus, verdict: Verdict | null, stopped: boolean) =>
  stopped ? "stopped" : status === "failed" ? "failed" : status === "done" ? (verdict ?? "").split(" ")[0] || "done" : "running";

export function Sidebar({ cfg, onNavigate }: { cfg: Config; onNavigate: () => void }) {
  const history = useStore((s) => s.history);
  const current = useStore((s) => s.thread);
  const runs = useStore((s) => s.runs);
  const [q, setQ] = useState("");
  const u = cfg.user;
  const canAdmin = u.permissions.some((p) => ["manage_users", "manage_connectors", "view_audit", "edit_dictionary"].includes(p));
  const live = cfg.llm_mode === "live";

  const items = useMemo(() => history.filter((h) => !q || h.hypothesis.toLowerCase().includes(q.toLowerCase())), [history, q]);
  const groups = useMemo(() => {
    const m = new Map<string, typeof items>();
    items.forEach((h) => m.set(bucket(h.created_at), [...(m.get(bucket(h.created_at)) ?? []), h]));
    return [...m.entries()];
  }, [items]);
  const used = cfg.runs_today;

  return (
    <aside className="nc-side" aria-label="Navigation">
      <div className="nc-brand">
        <Logo />
        <b>
          Neo<span>Cortex</span>
        </b>
      </div>

      <button
        className="nc-new"
        onClick={() => {
          actions.reset();
          onNavigate();
        }}
      >
        <Plus size={16} /> New analysis
      </button>

      <div className="nc-seg" role="tablist" aria-label="Whose analyses">
        <button role="tab" aria-selected="true" className="on">Me</button>
        <button role="tab" aria-selected="false" disabled className="locked" title="Sharing is not part of this version yet">
          <Lock size={11} /> Shared with me
        </button>
      </div>

      <label className="nc-search">
        <Search size={14} />
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search past analyses" aria-label="Search past analyses" autoComplete="off" />
      </label>

      <div className="nc-recents">
        {items.length === 0 && <p className="nc-faint">{q ? "No matches." : "Nothing yet. Ask your first question."}</p>}
        {groups.map(([label, list]) => (
          <section key={label} aria-label={label}>
            <h4>{label}</h4>
            {list.map((h) => {
              const lv = runs[h.id];
              const status = lv ? (lv.status === "loading" ? h.status : (lv.status as RunStatus)) : h.status;
              const verdict = (lv?.data?.report?.verdict ?? h.verdict) as Verdict | null;
              const running = status === "queued" || status === "running";
              return (
                <button key={h.id} className={`nc-ritem ${current.includes(h.id) ? "on" : ""}`} aria-current={current.includes(h.id) ? "page" : undefined}
                  onClick={() => { actions.open(h.id); onNavigate(); }}>
                  {running ? <Spinner size={10} /> : <span className={`nc-dot nc-dot--${dot(status, verdict, h.stopped).toLowerCase()}`} />}
                  <span className="t">
                    <span className="q">{h.hypothesis}</span>
                    <small>
                      {running ? "Working…" : verdict ?? (status === "failed" ? (h.stopped ? "Stopped" : "Did not finish") : "")}
                      {h.owner ? ` · ${h.owner}` : ""} · {ago(h.created_at)}
                    </small>
                  </span>
                </button>
              );
            })}
          </section>
        ))}
      </div>

      <div className="nc-foot">
        <div className="nc-usage" title={live ? `${used} live ${used === 1 ? "analysis" : "analyses"} today` : "Demo mode: answers are scripted samples. Queries and verification are real."}>
          <div className="row">
            <span className={`nc-badge ${live ? "live" : ""}`}>{live ? "Live" : "Demo mode"}</span>
            {(cfg.model || !live) && <span className="model">{live ? cfg.model : "sample answers, real queries"}</span>}
          </div>
        </div>
        <div className="nc-who">
          <div className="avatar">{(u.name || u.email)[0].toUpperCase()}</div>
          <div className="info">
            <b>{u.name}</b>
            <span>
              {u.role_label}
              {u.org ? ` · ${u.org}` : ""}
            </span>
          </div>
          {canAdmin && (
            <a className="icon" href="/admin" title="Settings" aria-label="Settings">
              <Settings size={16} />
            </a>
          )}
          <button
            className="icon"
            title="Sign out"
            aria-label="Sign out"
            onClick={async () => {
              await api("/api/auth/logout", { method: "POST" });
              location.href = "/";
            }}
          >
            <LogOut size={16} />
          </button>
        </div>
      </div>
    </aside>
  );
}
