import { useEffect, useRef, useState, type FC, type ReactNode } from "react";
import { Check, ChevronRight, Copy, Download, ScrollText, X } from "lucide-react";
import { api, type Claim, type Me, type Query, type Report, type RunData, type Verification } from "../api";
import { copyReport, downloadReport } from "../export";
import { CONFIDENCE_KIND, VERDICT_KIND, fmt } from "../format";
import { actions, useStore } from "../store";
import { Pill, Spinner } from "./ui";

const KIND: Record<string, string> = { sql: "SQL", calls: "Calls", python: "Python", usage: "Analytics", tickets: "Tickets", feedback: "Surveys" };
const STANCE = { supports: "ok", "partly supports": "info", silent: "gray", contradicts: "bad" } as const;
const STEP: Record<string, string> = {
  "input.check": "Input checked", "run.start": "Analysis started", "tool.get_schema": "Read the data dictionary", "tool.run_sql": "Queried the warehouse",
  "tool.search_call_notes": "Searched call notes", "tool.run_python": "Ran a computation", "tool.submit_findings": "Submitted findings", "run.finish": "Analysis finished",
  "run.export": "Report exported", "tool.run_code": "Ran analysis code", "tool.list_usage_tools": "Read the analytics tool list", "tool.query_usage": "Queried product analytics",
  "tool.search_support_tickets": "Searched support tickets", "tool.search_survey_feedback": "Searched survey feedback",
};

export const ReportPanel: FC<{ me: Me | null; canExport: boolean }> = ({ canExport }) => {
  const panel = useStore((s) => s.panel);
  const run = useStore((s) => (s.panel ? s.runs[s.panel.runId] : undefined));
  const [copied, setCopied] = useState(false);
  if (!panel || !run?.data) return <aside className="nc-panel" aria-hidden="true" />;
  const d = run.data;
  const r = d.report;
  const nEv = Object.keys(d.queries ?? {}).length;
  const tabs: [typeof panel.tab, string, number?][] = r ? [["report", "Report"], ["evidence", "Evidence", nEv], ["audit", "Audit"]] : [["audit", "Audit"]];
  const tab = r ? panel.tab : "audit";
  const isQ = r?.verdict === "Answered" || r?.verdict === "Cannot answer";
  return (
    <aside className="nc-panel is-open" aria-label="Report">
      <header className="hd">
        <span className="tile"><ScrollText size={18} /></span>
        <div className="dt">
          <b>{r ? (isQ ? "Answer and evidence" : "Hypothesis report") : "Analysis that did not finish"}</b>
          <span>{d.hypothesis.slice(0, 110)}</span>
        </div>
        {r && canExport && (
          <>
            <button className="nc-icon" title="Copy as Markdown" aria-label="Copy as Markdown" onClick={async () => { await copyReport(d.id); setCopied(true); setTimeout(() => setCopied(false), 1400); }}>
              {copied ? <Check size={16} /> : <Copy size={16} />}
            </button>
            <button className="nc-icon" title="Download" aria-label="Download report" onClick={() => downloadReport(d.id)}><Download size={16} /></button>
          </>
        )}
        <button className="nc-icon" title="Close" aria-label="Close" onClick={() => actions.closePanel()}><X size={16} /></button>
      </header>
      <nav className="tabs" role="tablist">
        {tabs.map(([k, l, n]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => actions.openPanel(d.id, k)}>
            {l}{n != null && <span className="n">{n}</span>}
          </button>
        ))}
      </nav>
      <div className="bd">
        {tab === "report" && r && d.verification && <ReportTab d={d} r={r} v={d.verification} />}
        {tab === "evidence" && <EvidenceTab d={d} focus={panel.focus} />}
        {tab === "audit" && <AuditTab d={d} />}
      </div>
    </aside>
  );
};

const Cite: FC<{ d: RunData; id: string; bad?: boolean }> = ({ d, id, bad }) => (
  <button className={`nc-cite ${bad ? "bad" : ""}`} title={`Open evidence ${id}`} onClick={() => actions.openPanel(d.id, "evidence", id)}>{id}</button>
);
const Section: FC<{ title: string; children: ReactNode }> = ({ title, children }) => (<><h2>{title}</h2>{children}</>);

const ReportTab: FC<{ d: RunData; r: Report; v: Verification }> = ({ d, r, v }) => {
  const bad = new Set((v.unverified ?? []).map((b) => b.text));
  const s = r.sizing;
  const isQ = r.verdict === "Answered" || r.verdict === "Cannot answer";
  const claim = (c: Claim, i: number) => <li key={i}>{c.text} {c.query_id && <Cite d={d} id={c.query_id} bad={bad.has(c.text)} />}</li>;
  return (
    <div className="rp">
      <div className={`nc-verdict nc-verdict--${VERDICT_KIND[r.verdict]}`}>
        <div className="pills">
          <Pill kind={VERDICT_KIND[r.verdict]}>{r.verdict}</Pill>
          <Pill kind={CONFIDENCE_KIND[r.confidence]}>{r.confidence} confidence</Pill>
          <Pill kind={v.passed ? "ok" : "warn"}>{v.verified}/{v.total_claims} numbers verified</Pill>
        </div>
        <p className="hl">{r.headline}</p>
      </div>
      <Section title="Summary">
        <p>{r.recommendation_summary}</p>
        <ul className="mut">{(r.confidence_reasons ?? []).map((x, i) => <li key={i}>{x}</li>)}</ul>
        {(r.access_gaps ?? []).map((g, i) => <div key={i} className="nc-gap">{g}</div>)}
        <p className="mut">Understood as: {r.hypothesis_as_understood}</p>
      </Section>
      {!isQ && (
        <Section title="Impact sizing">
          {s.can_size && (s.unit_orders || s.unit_revenue) ? (
            <>
              <div className="kpis">
                {(["low", "base", "high"] as const).map((k) => (
                  <div key={k} className={`kpi ${k === "base" ? "base" : ""}`}>
                    <div className="c">{k} case</div>
                    <div className="v">{s.unit_orders ? fmt(s.unit_orders[k]) : `$${fmt(s.unit_revenue![k])}`}</div>
                    <div className="l">{s.unit_orders ? `lost orders${s.unit_revenue ? `, about $${fmt(s.unit_revenue[k])}` : ""}` : "revenue at stake"}</div>
                  </div>
                ))}
              </div>
              <p className="mut">{s.formula} Computed in the sandbox: {[...new Set(s.claims.map((c) => c.query_id))].map((i) => <Cite key={i} d={d} id={i} />)}</p>
              <h3>Assumptions</h3>
              <ul>{s.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ul>
            </>
          ) : <div className="nc-note">Cannot be sized. {s.reason}</div>}
        </Section>
      )}
      <Section title="Evidence">
        {r.evidence.map((sec, i) => (<div key={i}><h3>{sec.title}</h3><ul>{sec.claims.map(claim)}</ul></div>))}
      </Section>
      {r.triangulation.length > 0 && (
        <Section title="Do the sources agree?">
          <table className="t"><thead><tr><th>Source</th><th>Signal</th><th>Stance</th></tr></thead>
            <tbody>{r.triangulation.map((t, i) => <tr key={i}><td>{t.source}</td><td>{t.signal}</td><td><Pill kind={STANCE[t.stance] ?? "gray"}>{t.stance}</Pill></td></tr>)}</tbody></table>
        </Section>
      )}
      {r.recommendations.length > 0 && (
        <Section title="Recommendations">
          {r.recommendations.map((x, i) => (
            <div key={i} className="rec"><b>{i + 1}. {x.title}</b>
              <dl><dt>Impact</dt><dd>{x.impact}</dd><dt>Effort</dt><dd>{x.effort}</dd><dt>Risks</dt><dd>{x.risks}</dd><dt>Validate by</dt><dd>{x.validation}</dd></dl></div>
          ))}
        </Section>
      )}
      {r.limitations.length > 0 && <Section title="Limitations"><ul>{r.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul></Section>}
    </div>
  );
};

const EvidenceTab: FC<{ d: RunData; focus?: string }> = ({ d, focus }) => {
  const qs = Object.values(d.queries ?? {});
  const [open, setOpen] = useState<Record<string, boolean>>(focus ? { [focus]: true } : {});
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focus) return;
    setOpen((o) => ({ ...o, [focus]: true }));
    requestAnimationFrame(() => ref.current?.querySelector(`[data-ev="${CSS.escape(focus)}"]`)?.scrollIntoView({ block: "start", behavior: "smooth" }));
  }, [focus]);
  return (
    <div className="rp" ref={ref}>
      <p className="mut">Every number in the report links to one of these. Personal data was redacted before the model saw it.</p>
      {qs.map((q: Query) => (
        <div key={q.id} data-ev={q.id} className={`nc-ev ${open[q.id] ? "is-open" : ""} ${focus === q.id ? "is-hl" : ""}`}>
          <button className="h" onClick={() => setOpen((o) => ({ ...o, [q.id]: !o[q.id] }))} aria-expanded={!!open[q.id]}>
            <span className="k">{KIND[q.kind] ?? q.kind}</span><span className="qid">{q.id}</span><span className="tt">{q.title}</span><ChevronRight size={15} className="chev" />
          </button>
          {open[q.id] && (
            <div className="b">
              {q.error ? <div className="nc-gap">{q.error}</div> : <div className="mut">{q.row_count ?? 0} rows{q.ms ? `, ${q.ms} ms` : ""}</div>}
              <h3>{({ sql: "Query", python: "Code", usage: "Tool call" } as Record<string, string>)[q.kind] ?? "Keywords"}</h3>
              <pre>{q.input}</pre>
              {q.columns && q.columns.length > 0 && (
                <>
                  <h3>Result{q.truncated ? " (truncated)" : ""}</h3>
                  <div className="scroll"><table className="t"><thead><tr>{q.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                    <tbody>{q.rows.slice(0, 50).map((row, i) => <tr key={i}>{row.map((c, j) => <td key={j}>{fmt(c)}</td>)}</tr>)}</tbody></table></div>
                </>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
};

type Entry = { seq: number; ts: string; action: string; decision: string; user_email?: string; actor_type?: string; agent_id?: string; hash: string; detail?: Record<string, any> };
const note = (e: Entry) => {
  const x = e.detail ?? {}, out: string[] = [];
  if (x.reason) out.push(x.reason);
  if (x.tables) out.push("tables: " + x.tables.join(", "));
  if (x.rows != null) out.push(x.rows + " rows");
  if (x.masked?.length) out.push("masked: " + x.masked.join(", "));
  if (x.keywords) out.push("keywords: " + x.keywords.join(", "));
  if (x.status) out.push(x.status);
  return out.join(" · ");
};

const AuditTab: FC<{ d: RunData }> = ({ d }) => {
  const [items, setItems] = useState<Entry[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    setItems(null);
    api<{ items: Entry[] }>(`/api/runs/${d.id}/audit`).then((x) => setItems(x.items)).catch((e) => setErr(e.message));
  }, [d.id]);
  const v = d.verification, u = d.usage;
  return (
    <div className="rp">
      {!d.report && <div className="nc-gap">{d.error || "The analysis did not finish."}</div>}
      <h2>Audit trail</h2>
      <p className="mut">Every step taken for this analysis, by whom and through which agent. Entries are hash-chained.</p>
      {err && <div className="nc-gap">{err}</div>}
      {!items && !err && <p className="mut"><Spinner size={12} /> Loading…</p>}
      {items?.length === 0 && <p className="mut">No entries.</p>}
      {items?.map((e) => (
        <details key={e.seq} className="nc-trail">
          <summary>
            <span className="when">{new Date(e.ts).toLocaleTimeString()}</span>
            <span className="what">{STEP[e.action] ?? e.action}<small>{e.user_email || e.actor_type}{e.agent_id ? ` via ${e.agent_id}` : ""}</small>{note(e) && <small>{note(e)}</small>}</span>
            <span className={`dec dec-${e.decision}`}>{e.decision}</span>
          </summary>
          <pre>{JSON.stringify(e.detail, null, 2)}{`\nentry ${e.seq}, hash ${e.hash.slice(0, 20)}…`}</pre>
        </details>
      ))}
      {v && (
        <>
          <h2>Number verification</h2>
          <p>{v.verified} of {v.total_claims} claims matched the cited query result ({Math.round(v.coverage * 100)}%). <Pill kind={v.passed ? "ok" : "warn"}>{v.passed ? "Passed" : "Needs review"}</Pill></p>
          {(v.unverified ?? []).map((b, i) => <div key={i} className="nc-gap">{b.text}: {b.problem}</div>)}
        </>
      )}
      <h2>Run details</h2>
      <table className="t"><tbody>
        <tr><th>Model</th><td>{d.model} ({d.llm_mode})</td></tr>
        <tr><th>Access profile</th><td>{d.role}</td></tr>
        <tr><th>Model calls</th><td>{u.requests}</td></tr>
        <tr><th>Tokens</th><td>{fmt(u.input_tokens)} in, {fmt(u.output_tokens)} out</td></tr>
        {d.cost_usd_est != null && <tr><th>Est. cost</th><td>${d.cost_usd_est}</td></tr>}
        <tr><th>Duration</th><td>{d.elapsed_s}s</td></tr>
      </tbody></table>
    </div>
  );
};
