# NeoCortex: The Agentic Product Analytics Manager

**One-pager (Why / What / How)** | Audience: product, engineering, and the coding agent that builds the MVP

**In one line:** NeoCortex turns five disconnected data sources into one defensible, sized product opportunity in hours instead of weeks. It runs inside the customer's own network.

---

# WHY

## 1. Problem statement

Product opportunity evidence lives in five places. No single tool joins them.

| Source | Typical tools | What it tells a PM |
|---|---|---|
| Product usage | Mixpanel, Amplitude | Where users drop off, and how many |
| Session recordings | Hotjar, Clarity, Fullstory | How users struggle |
| Support tickets | Zendesk, Freshdesk, Intercom | What users complain about |
| Sales and CS calls | Grain, Otter | What users and buyers ask for |
| Transactions (read-only DB) | Postgres, MySQL, warehouse | What it costs or earns in revenue, orders, cancellations |

To prioritise, a PM must "size" an opportunity across all five. That means queueing for an analyst, reconciling metric definitions, and stitching a story together. One hypothesis can take weeks. The decision then has to survive a senior stakeholder review.

**Evidence the pain is real** (third-party surveys, directional):

- **Waiting on analysis:** In a Sigma survey, 25% of business users gave up on an answer because the analysis took too long. Analysts spent up to 49% of their time on ad hoc reports. ([Sigma](https://www.sigmacomputing.com/blog/the-data-language-barrier-is-killing-your-companys-insights)) Fivetran found analysts spend only about half their time on actual analysis. ([Fivetran](https://www.fivetran.com/press/survey-says-data-analytics-plagued-with-inefficiencies))
- **PM time pressure:** Nearly half of product teams lack time for strategic planning, roadmaps, or data analysis. ([Atlassian, State of Product 2026](https://www.atlassian.com/blog/announcements/state-of-product-2026))
- **Data sovereignty blocks AI:** 93% of organisations say they worry about exposing proprietary data to AI, yet 61% still send sensitive data to public cloud AI. ([Fortanix via HPCwire](https://www.hpcwire.com/bigdatawire/this-just-in/fortanix-survey-finds-41-of-enterprises-blocked-an-ai-deployment-over-security/)) In a Cloudian survey, 93% of enterprises had repatriated, were repatriating, or were evaluating repatriating AI workloads. ([Cloudian, Mar 2026](https://www.storagenewsletter.com/wp-content/uploads/2026/03/Cloudian-AI-Infrastructure-Survey_Report.pdf))

## 2. How customers solve this today

| Approach | Where it breaks |
|---|---|
| Ask a data analyst | Backlog of days to weeks. Analyst time is scarce. |
| Manual spreadsheets and slide stitching | Slow, stale, and not repeatable. |
| Chat with a general LLM (paste CSVs, tickets, transcripts) | Data leaves the premises. No access control. Numbers cannot be traced to a query. |
| Vendor AI inside each tool (Amplitude, Mixpanel, Zendesk, Intercom, Hotjar/Clarity) | Each AI sees only its own silo. No cross-source sizing. |
| Generic agents over many MCP servers | Tool definitions flood the context window. Weak identity and PII controls. |

## 3. What exists in the market

*Categories are from public product knowledge. Verify before external use.*

| Category | Examples | Gap vs. this problem |
|---|---|---|
| Product analytics with AI agents | Amplitude AI agents and MCP, Mixpanel AI, Pendo | Strong on usage data. Weak on tickets, calls, and transactions. |
| Voice-of-customer AI | Dovetail, Enterpret, Productboard | Strong on qualitative themes. Weak on quantified sizing. |
| NL-to-SQL and BI agents | ThoughtSpot, Snowflake Cortex Analyst, Databricks Genie, Hex | Strong on structured data. No recordings, calls, or tickets. |
| Support and enterprise-search AI | Zendesk AI, Intercom Fin, Glean | Resolve tickets or find documents. Do not size product work. |

## 4. What makes NeoCortex unique

- **Cross-source opportunity sizing.** One answer built from usage, recordings, tickets, calls, and transactions, with a confidence score and linked evidence.
- **Data sovereignty.** The LLM is self-hosted inside the customer's VPC. No data leaves the premises.
- **Agent identity with on-behalf-of access.** The agent has its own identity. Every call carries the logged-in user's role-based access. A PM never sees data they could not open themselves.
- **PII redaction before the model.** Incoming data is scrubbed before any LLM call.
- **Code mode for tool calling.** The agent picks only the tools a hypothesis needs, then writes code against them. Cloudflare reports its Code Mode cut a 2,500-endpoint API from about 1.17M tokens to about 1,000. ([Cloudflare](https://blog.cloudflare.com/code-mode-mcp/)) Anthropic reports 150,000 to 2,000 tokens on one workflow. ([Anthropic](https://www.anthropic.com/research/code-execution-with-mcp)) Both are vendor benchmarks. Treat our own savings as a target to measure.
- **Editable context layer.** Data dictionaries and metric definitions are inferred from business documents. Business users can edit them.

---

# WHAT

## 5. Ideal user and first 100 users

**Primary user:** A product manager or group PM at a digital-distribution business (SaaS, fintech, e-commerce, health). The company has 100 to 2,000 employees, uses at least three of the five source types, and has a data residency or security constraint that blocks cloud AI.

**Secondary users:** Head of Product (consumes the report), data analyst (curates the context layer), security lead (approves deployment).

| Phase | Target | Tactic |
|---|---|---|
| 1. Design partners | 10 PMs, 3 to 5 companies | Founder-led outreach to regulated and EU companies. Free pilot in exchange for weekly feedback and a case study. |
| 2. Land and expand | 40 more | Each partner brings 3 to 5 PMs. Publish "opportunity sizing teardown" posts using anonymised pilot results. |
| 3. Community pull | 50 more | List connectors in MCP directories. Open-source the context-layer format. Talk at PM communities. Partner with Mixpanel and Amplitude implementation agencies. |

**Viability signals (targets, not measured):**

| Metric | Target |
|---|---|
| Time from hypothesis to sized opportunity | Under 1 day (baseline: weeks) |
| Share of report numbers traceable to a logged query | 100% |
| Weekly active PMs per design-partner company | 3 or more |
| PM answer "I would defend this in the room" | 70% or more |

*Pricing hypothesis:* per-seat plus a platform fee for self-hosted deployment. To be tested in phase 1.

**Usability and security principles:**

- **Show the work.** Every number links to the query, source, and filters that produced it.
- **Ask before guessing.** If a metric definition is ambiguous, the agent asks the user. The answer is saved to the context layer.
- **Least privilege.** Read-only connectors. On-behalf-of tokens only. No shared service account for user data.
- **Audit everything.** Immutable log of who asked what, which tools ran, and which data was touched.
- **Raw rows stay in the sandbox.** Only aggregates and redacted excerpts reach the LLM.

---

# HOW

## 6. How the agent gathers business and data context

1. **Ingest documents.** Admin points NeoCortex at PRDs, metric wikis, SQL files, dashboards, and schema docs.
2. **Infer definitions.** The agent drafts data dictionaries (tables, columns, joins) and metric definitions (for example "activation", "churn"), each with its source document.
3. **Review and edit.** Business users approve or edit every definition in a UI. Edits are versioned and win over inference.
4. **Probe the sources.** A read-only profiler samples schemas, event names, and ticket tags, then links them to metric definitions.
5. **Resolve identity.** A customer ID map joins user IDs across the analytics tool, ticketing tool, call tool, and database.
6. **Learn from use.** Clarifications and corrections from PMs flow back into the context layer.

## 7. High-level technical implementation

```mermaid
flowchart TD
    PM[PM asks a hypothesis in chat UI] --> SSO[SSO login and user role]
    SSO --> ORCH[Orchestrator agent in customer VPC]
    ORCH --> IDP[Agent identity plus on-behalf-of token exchange]
    ORCH --> CTX[(Context layer: data dictionary and metric definitions)]
    DOCS[Business documents] --> INFER[Definition inference job]
    INFER --> CTX
    CTX --> EDIT[Business user edits in UI]
    EDIT --> CTX
    ORCH --> PLAN[Planner selects only the tools this hypothesis needs]
    PLAN --> CODE[Code mode: LLM writes code against selected tool SDKs]
    CODE --> SBX[Sandbox runs code with no network except gateway]
    SBX --> GW[MCP gateway: RBAC check using user token, rate limits, audit log]
    GW --> C1[Usage: Mixpanel or Amplitude]
    GW --> C2[Recordings: Hotjar, Clarity, Fullstory]
    GW --> C3[Tickets: Zendesk, Freshdesk, Intercom]
    GW --> C4[Calls: Grain, Otter]
    GW --> C5[(Read-only transactional DB)]
    C1 & C2 & C3 & C4 & C5 --> PII[PII redaction before any model sees data]
    PII --> SBX
    SBX --> AGG[Aggregates and redacted excerpts only]
    AGG --> LLM[Self-hosted LLM in VPC]
    LLM --> SIZE[Sizing engine: reach x frequency x value, plus qualitative evidence]
    SIZE --> REPORT[Ranked opportunities with confidence and cited queries]
    REPORT --> PM
    REPORT --> AUDIT[(Audit log)]
```

**Suggested stack (for the coding agent):**

| Layer | Choice |
|---|---|
| Backend and orchestration | Python, FastAPI, an agent framework with MCP client support |
| Self-hosted LLM | vLLM serving an open-weight model, behind an OpenAI-compatible API |
| Context layer | Postgres with pgvector, versioned definitions, simple web editor |
| Identity | OIDC SSO. OAuth 2.0 token exchange (RFC 8693) for on-behalf-of. Policy checks in OPA. |
| Code mode sandbox | gVisor or Firecracker container, egress allowed to the MCP gateway only |
| PII redaction | Microsoft Presidio plus custom rules, run before data reaches the LLM |
| Deployment | Helm chart and Terraform for the customer's VPC |

**MVP scope (build in this order):**

1. Context layer with document ingestion and editable metric definitions.
2. Connectors for Mixpanel, Zendesk, one call-notes source, and a read-only Postgres. Add recordings (Clarity or Hotjar summaries) after.
3. Gateway with SSO, on-behalf-of RBAC, and audit log.
4. PII redaction and the self-hosted LLM path.
5. Code mode planner and sandbox.
6. Sizing engine and cited report.

**Feasibility risks:**

| Risk | Mitigation |
|---|---|
| Open-weight model weaker than frontier models | Keep LLM work narrow: code writing and summarising aggregates. Make the model pluggable. |
| Recordings are video | Use vendor-provided summaries, events, and frustration signals, not raw video. |
| PII redaction misses | Allow-list columns, redact in the gateway, run red-team tests, treat misses as P0 bugs. |
| Hallucinated numbers | Numbers come only from executed queries. Report refuses claims without a cited query. |
| Cross-source user matching is messy | Show match rate and confidence. Never hide low-coverage joins. |

**Acceptance criteria for the MVP:** On a seeded demo dataset, a PM asks one hypothesis and receives a ranked, sized opportunity report where (a) every number links to a logged query, (b) a user without access to a source sees no data from it, (c) a planted fake SSN and email never appear in any LLM prompt log, and (d) tool-definition tokens per request are measured and reported against a baseline that loads all tools.
