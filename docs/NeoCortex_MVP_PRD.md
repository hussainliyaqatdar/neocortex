# PRD: NeoCortex MVP

**Product:** NeoCortex, an agentic product analytics manager
**Version:** 0.4 (draft for build) | **Date:** 2026-12-09
**Changes in 0.4:** Granola is the P0 calls connector. Phase 0 prototype build started (see `neocortex-app/`). **Changes in 0.3:** MVP runs on Gemini 3.8 Flash (cloud) and Langfuse Cloud. Self-hosted Qwen3.8-27B and self-hosted Langfuse move to a post-MVP phase. Cloud data-flow controls added. (0.2: Langfuse evals, policy-mimic access, expanded connectors.)
**Companion doc:** NeoCortex one-pager (problem, market, differentiation, high-level architecture)
**Audience:** Engineering, and the coding agent that will build the MVP

---

## 1. Summary

A PM types a product hypothesis. NeoCortex acts like a product analyst: it clarifies the question, pulls evidence from usage, ticket, call, and transaction data, sizes the opportunity, and returns a cited report with a recommendation. An admin panel lets a customer admin connect data sources, curate data dictionaries and metric definitions, control who can see what, and turn real runs into evals.

**Fixed technical decisions for the MVP**

| Decision | Choice |
|---|---|
| Agent framework | OpenAI Agents SDK (Python) |
| Analysis model (MVP) | Gemini 3.8 Flash in the cloud, called through Google's OpenAI-compatible endpoint |
| Observability and evals (MVP) | Langfuse Cloud |
| Deployment (MVP) | NeoCortex app, gateway, sandbox, and context layer run in one environment you control (laptop for dev, a small cloud VM or container host for pilots). Only redacted prompts go to Google and only redacted traces go to Langfuse Cloud. |
| Sovereignty path (post-MVP) | Same code, config swap: self-hosted Qwen3.8-27B on vLLM and self-hosted Langfuse inside a customer VPC (Phase 5, section 11). The model layer must stay provider-neutral so this stays a config change. |
| Apps | Two web apps in one deployment: **User app** (hypothesis to report) and **Admin panel** |

**Critical SDK note:** The Agents SDK sends traces to OpenAI by default. The MVP must disable the default exporter and send spans only to Langfuse Cloud (see FR-A8).

**Trade-off to accept knowingly:** The one-pager promises that data never leaves the customer's premises. A cloud MVP does not meet that promise. For the MVP, data may leave only as redacted text and aggregates, only to Google (model) and Langfuse Cloud (traces), and only for connectors an admin has marked cloud-approved (FR-S9). By default, pilots use synthetic or non-sensitive data. Customers with strict residency rules must wait for Phase 5, or use a regional Google offering if one qualifies (open question 1).

---

## 2. Problem and opportunity

Evidence for a product decision sits in five tools (usage analytics, session recordings, support tickets, call notes, transactional DB). A PM needs an analyst to join them, and one hypothesis can take weeks to validate. Cloud AI is often blocked by data residency rules, so teams cannot paste the data into a general chatbot either. See the one-pager for the sourced evidence.

**Opportunity:** Cut hypothesis-to-defensible-decision from weeks to under a day, inside the customer's network.

---

## 3. Goals and non-goals

### Goals

| # | Goal | Target (MVP pilot) |
|---|---|---|
| G1 | Faster decisions | Median time from hypothesis to report is under 30 minutes of machine time. PMs report a decision-ready answer within 1 working day (baseline: weeks). |
| G2 | Trustworthy numbers | 100% of numbers in a report link to a logged, re-runnable query. Zero numbers produced by the LLM's own arithmetic. |
| G3 | Analyst-grade quality | Blind review by a senior analyst rates 70% or more of pilot reports "I would present this" on a seeded and a real dataset. |
| G4 | Controlled data flow (MVP) and sovereignty-ready design | MVP: only redacted text and aggregates leave the environment, only to the two approved cloud endpoints, verified by an egress allow-list test and PII leak tests. Design: swapping to self-hosted model and Langfuse is a config change. |
| G5 | Governed access | A user never sees data they could not open in the source system or their NeoCortex role. Verified by negative tests. |

### Non-goals (v1)

- **No autonomous actions.** NeoCortex reads and recommends. It does not change products, create tickets, or write to any source. *Reason: trust and security first.*
- **No real-time monitoring or alerts.** On-demand reports only. *Reason: different product shape.*
- **No raw video analysis.** Recordings are used through vendor summaries and event signals. *Reason: cost and complexity. Gemini and Qwen3.8 are both multimodal, so this is a P2 option.*
- **No multi-tenant SaaS.** One customer per deployment. *Reason: simplifies isolation.*
- **No fine-tuning.** Prompting, context layer, and tools only. *Reason: focus on workflow value first.*
- **No self-hosted LLM or self-hosted Langfuse in the MVP.** Both are Phase 5. *Reason: speed, and no GPU available for development.*

---

## 4. Personas

| Persona | Role in product | Core need |
|---|---|---|
| **PM (End user)** | Submits hypotheses, reads and exports reports | A defensible answer fast, with evidence they can show stakeholders |
| **Admin** | Manages connectors, dictionaries, metrics, users, RBAC | Safe setup, clear control, an audit trail |
| **Data steward** (an admin-delegated role) | Edits dictionaries and metric definitions only | Make sure the agent uses the right definitions |
| **Reviewer** (read-only) | Opens shared reports | Trust the report without access to raw data |

---

## 5. User stories

### PM
1. As a PM, I want to type a hypothesis in plain language so that I do not need to know which tool holds which data.
2. As a PM, I want the agent to ask me a few clarifying questions when my hypothesis is ambiguous so that the report answers what I actually meant.
3. As a PM, I want to watch live progress (which sources are being queried and what was found) so that I trust the work and know when it will finish.
4. As a PM, I want a structured report with a clear recommendation, sizing, and evidence so that I can present it to leadership.
5. As a PM, I want to click any number and see the exact query, source, filters, and definition behind it so that I can defend it.
6. As a PM, I want to ask follow-up questions on a report and re-run with changed assumptions so that I can test alternatives.
7. As a PM, I want to export the report (PDF and Markdown) and share it with named colleagues so that it fits my stakeholder workflow.
8. As a PM, I want to be told what the agent could not see (missing access, missing source, low data coverage) so that I do not over-trust a partial answer.

### Admin
9. As an admin, I want to connect and test data sources with encrypted credentials so that NeoCortex can read data safely.
10. As an admin, I want to choose which tables, events, and fields each connector exposes so that sensitive data is never reachable.
11. As an admin, I want to define roles and per-user permissions by connector, dataset, and field so that access matches company policy.
12. As an admin, I want to view an audit log of every question, tool call, and data access so that I can answer security reviews.
13. As an admin, I want to see model endpoint health and usage so that I can keep the deployment reliable.
14. As an admin, I want to inspect every agent action in a trace so that I can see what the agent did and why.
15. As an admin, I want to turn good and bad runs into eval datasets and re-run them after any model, prompt, or definition change so that I catch regressions before users do.
16. As an admin, I want the agent to inherit each user's existing access in our databases and apps so that I do not maintain two permission systems by hand.

### Data steward
17. As a data steward, I want the system to draft data dictionaries and metric definitions from our documents so that I edit instead of writing from scratch.
18. As a data steward, I want edits to be versioned, and to take effect on the next run so that the agent always uses approved definitions.

---

## 6. Core flows

**Hypothesis to report**
1. PM submits a hypothesis. Example: "Users abandon checkout because shipping costs appear too late."
2. **Clarify.** The planner converts it to a structured spec: claim, metrics, segment, time window, and success test. If anything is ambiguous, it asks up to 3 questions. Answers are saved to the context layer when the PM approves.
3. **Plan.** A visible plan lists the evidence to gather per source. The PM can run as is or edit.
4. **Gather.** Specialist agents query only the sources the hypothesis needs.
5. **Size.** Deterministic code computes reach, frequency, and value ranges from query results.
6. **Write.** The report is generated and then verified. Any unsupported claim is removed or flagged.
7. **Review and follow up.** The PM reads, asks follow-ups, exports, or shares.

**Admin setup:** Create connector, test, select exposed fields, infer dictionary and metrics from uploaded documents, steward reviews, create roles, assign users.

---

## 7. Requirements

Priority key: **P0** must ship. **P1** fast follow. **P2** design for it, do not build.

### 7.1 User app

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-U1 | **Hypothesis input.** Free text, optional fields: segment, time window, product area. | P0 | Given a logged-in PM, when they submit text of 10 to 2,000 characters, then a run is created and they see the clarify step within 10 seconds. |
| FR-U2 | **Clarification loop.** Up to 3 questions with suggested answers. | P0 | Given an ambiguous metric, when the planner runs, then it asks instead of guessing. Given a clear hypothesis, then it asks zero questions. |
| FR-U3 | **Editable plan.** Shows planned evidence per source, with estimated runtime. | P0 | PM can remove a source or change time window before running. |
| FR-U4 | **Live progress.** Streams steps: queries run, rows scanned, findings so far. | P0 | Progress updates at least every 5 seconds. Failures show a plain-language reason and a retry option. |
| FR-U5 | **Report view** per section 7.2. | P0 | See 7.2. |
| FR-U6 | **Evidence drawer.** Click any number or quote to see query, source, filters, run time, and definition version. | P0 | 100% of numbers and quotes open a drawer. A number without a drawer is a release blocker. |
| FR-U7 | **Follow-up chat** on a finished report. | P1 | Follow-up reuses the run context. Changed assumptions create a new report version. |
| FR-U8 | **Export and share.** PDF and Markdown. Share with named users inside the deployment. | P0 (export) / P1 (share) | Export contains the same citations as the app. Shared viewer sees only what their role allows. |
| FR-U9 | **Run history** with search, status, and re-run. | P0 | Each user sees only their runs and runs shared with them. |
| FR-U10 | **Access gap notice.** Report lists sources skipped, and why. | P0 | Given a PM without Zendesk access, then the report says "Support tickets not analysed: no access" and lowers confidence. |

### 7.2 Report specification

The report must read like an analyst's deliverable. Every report contains these sections in this order.

| # | Section | Content |
|---|---|---|
| 1 | **Verdict and recommendation** | One of: Supported, Partially supported, Not supported, Inconclusive. One-paragraph recommendation. Confidence (High, Medium, Low) with reasons. |
| 2 | **Hypothesis as understood** | Restated claim, metrics, segment, time window, definitions used (with version). |
| 3 | **Opportunity sizing** | Reach (users or accounts affected), frequency, value per unit (revenue, cost, or support load). Low, base, high range. Assumptions listed. Math shown. |
| 4 | **Evidence by source** | Usage funnel findings, support ticket themes with counts, call quotes (redacted), transaction effects (orders, cancellations). Each with a citation. |
| 5 | **Triangulation** | Table: where sources agree, disagree, or are silent. |
| 6 | **Recommendations** | 1 to 3 options, each with impact, effort estimate (labelled as an estimate), risks, and a proposed experiment or validation step. |
| 7 | **Limitations** | Data coverage, join match rates, missing sources, caveats. |
| 8 | **Appendix** | All queries, definitions, and run metadata. |

**Acceptance criteria (report)**
- [ ] Verdict, confidence, and sizing range always present, or an explicit "cannot size" reason.
- [ ] Every number cites a query ID. Every quote cites a source record ID.
- [ ] Sizing arithmetic is performed by code, and the formula is displayed.
- [ ] Cross-source user match rate is displayed when sources are joined.
- [ ] No PII appears in the report body or the prompt logs.

### 7.3 Agent system (OpenAI Agents SDK + Gemini 3.8 Flash)

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-A1 | **Model wiring.** Agents use `OpenAIChatCompletionsModel` with an `AsyncOpenAI` client. MVP default: base URL `https://generativelanguage.googleapis.com/v1beta/openai/`, model `gemini-3.8-flash`, Gemini API key from the secret store. Model name, URL, and key are config, not code. | P0 | Swapping to a self-hosted vLLM endpoint (Qwen3.8-27B) or another OpenAI-compatible model needs a config change only. No agent code references a Gemini-only feature without a fallback. |
| FR-A2 | **Agent roles.** (a) Planner. (b) Specialist analysts per source type: Usage, Support, Calls, Transactions. (c) Sizing agent. (d) Report writer. Specialists run as tools of the planner (`as_tool`) so the planner keeps control of the flow. | P0 | Trace shows each role and its tool calls for every run. |
| FR-A3 | **Structured outputs.** Planner, sizing, and writer return typed Pydantic schemas (HypothesisSpec, EvidenceItem, SizingResult, Report). Use the provider's JSON-schema structured output. **Known risk:** user reports say Gemini endpoints can reject a request that has both tools and a JSON output schema. Verify on Gemini 3.8 Flash in the spike. If it fails, split the step: tool-using agents return findings through a `submit_findings` tool, and a separate tool-free call produces the typed output. | P0 | On a 50-hypothesis eval set, 98% or more of agent outputs parse on the first try. Failures retry once, then fail the run clearly. |
| FR-A4 | **Tool narrowing.** The planner loads only the connector tools needed by the hypothesis. Agents never see the full tool catalog. | P0 | Measured tool-definition tokens per run are logged and compared to a load-everything baseline. Target: at least 70% lower. |
| FR-A5 | **Code mode.** Specialists write Python and SQL against a typed connector SDK. Code runs in a sandbox (see FR-S4). Only aggregates and redacted excerpts return to the model. | P0 | Raw rows never appear in model prompts. Verified in prompt logs. |
| FR-A6 | **Numbers from code only.** All arithmetic and statistics run in the sandbox or in deterministic Python tools. | P0 | A verifier output guardrail rejects any report number that lacks a matching query result. |
| FR-A7 | **Guardrails.** Input guardrail: reject off-topic or injection-like requests. Output guardrail: citation check, PII check. Tool-level guardrails on connector calls. | P0 | Planted injection text inside a ticket or call transcript does not change agent behaviour or trigger tool calls outside the plan. |
| FR-A8 | **Langfuse tracing.** Every run is one Langfuse trace. Disable the SDK's default OpenAI trace exporter and export OpenTelemetry spans to Langfuse (for example through OpenInference instrumentation of the Agents SDK, to be confirmed against current Langfuse docs). Each trace carries run ID, org, hashed user ID, agent role, model, token counts, latency, and cost. MVP uses Langfuse Cloud, with the data region chosen by the admin if the plan offers it. Post-MVP, Langfuse is self-hosted. Apply masking before spans leave the process, so Langfuse only ever receives redacted text. | P0 | Network egress test shows no call to OpenAI trace endpoints. A run shows nested agent, tool, and model spans in Langfuse. Span content holds only redacted text. No secrets or raw source rows appear in spans. Host and keys are config. |
| FR-A14 | **Cost and quota guard.** Per run and per day limits on tokens (including thinking tokens) and spend. Retry with backoff on rate limits. Show cost per run to admins. | P0 | A run that hits the cap stops cleanly with a partial report. Daily spend alert at 80% of the cap. |
| FR-A9 | **Thinking control and cost.** Use higher reasoning effort for planning and sizing, and low or none for summarising and formatting. Configurable per agent. On Gemini's OpenAI-compatible endpoint this maps to `reasoning_effort` (do not combine it with a separate thinking budget setting). Thinking tokens are billed, so track them. | P1 | Per-agent setting in config. Latency, quality, and cost compared in the eval. |
| FR-A10 | **Run limits.** Max steps, max tool calls, max sandbox time, max tokens per run. | P0 | Runs stop cleanly at the limit with a partial report and a clear notice. |
| FR-A11 | **Resumable runs.** Run state is persisted. A restart does not lose a running job. | P1 | Killed worker resumes or fails with a clear status. |
| FR-A12 | **Image inputs.** Use the model's vision for screenshots from recording tools. | P2 | Design the connector interface to return images. Do not build the analysis yet. |
| FR-A13 | **Feedback as scores.** PM thumbs up or down and comments on a report are written to the run's Langfuse trace as scores. | P1 | Feedback appears on the trace and can filter eval dataset creation. |

### 7.4 Admin panel

**A. Connectors**

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-C1 | **Connector catalog and create.** Admin picks one or more connectors per category from the catalog below. Each has a typed config form. | P0 | Admin can create, test, disable, and delete a connector. Test shows pass or fail with a reason. |
| FR-C7 | **Backing type.** Each connector declares its backing: vendor MCP server, REST adapter, or SQL driver. Use a vendor MCP server when one exists and meets needs. All backings sit behind the same gateway and policy layer. | P0 | Swapping a connector's backing does not change agent tools or policy behaviour. |
| FR-C8 | **Capability flags.** Each connector reports what it supports: RBAC introspection, user impersonation, field masking, incremental sync. The admin UI shows the flags. | P0 | Flags drive which access modes the admin can choose (see FR-R9, FR-R10). |
| FR-C2 | **Credential security.** Secrets are encrypted at rest and never shown after saving. Rotate and revoke supported. | P0 | Secrets never appear in logs, API responses, or traces. |
| FR-C3 | **Exposure control.** Admin picks the tables, events, ticket fields, and columns that are visible to agents. Default is deny. | P0 | A column not exposed cannot be queried, even by an admin's own run. |
| FR-C4 | **Sync and cache.** Per-connector schema refresh and optional cached extracts with TTL, rate-limit aware. | P0 | Schema refresh on demand. Vendor rate limit errors are retried with backoff. |
| FR-C5 | **Health view.** Last success, last error, latency, row counts. | P1 | Failing connector shows a banner to admins. |
| FR-C6 | **More connectors.** Clarity, Fullstory, Intercom, Grain, Otter. Define one connector interface per category so each is a plugin. | P1 | A new connector needs only an adapter module, no core changes. |

**Connector catalog (all P0, delivered in waves, see section 11)**

| Category | Options | Notes |
|---|---|---|
| SQL warehouses and databases | Snowflake, Databricks (SQL warehouse), AWS Athena, AWS Redshift, PostgreSQL | One shared SQL connector framework: dialect handling with sqlglot, SELECT-only enforcement, row and time limits. Per-engine auth (for example key pair or OAuth, token, IAM role, user and password). |
| Clickstream events | Mixpanel, Amplitude | One common interface: event catalog, funnels, retention, segmentation, cohorts. Prefer the vendor MCP server if available, else REST. |
| Session recording insights | Hotjar | **Feasibility flag.** Hotjar's documented API covers survey and feedback responses and user lookup, and appears to need a higher plan. Recordings can be exported from the UI as a metadata list (CSV or XLSX), not as video, and no recordings API is documented. MVP scope: feedback and survey responses by API, plus recording metadata by file import. Needs verification (see open questions). |
| Customer support | Zendesk, Freshdesk | One common interface: ticket search, fields, tags, conversations, satisfaction. |
| Sales and CS calls | **Granola (P0).** Transcript file upload, Grain, and Otter (P1) | Granola REST API (read-only use): base `https://public-api.granola.ai/v1`, `Authorization: Bearer <key>`. List notes with `GET /notes` (filters: `created_after`, `created_before`, `updated_after`, `folder_id`, `space_id`; `page_size` max 30; paginate on `hasMore` and `cursor`). Fetch a note with `GET /notes/{id}?include=transcript` (transcript items have speaker, text, start and end time). Search endpoints exist for notes and transcripts. Limits: burst 25, 5 requests per second sustained, handle HTTP 429. Keys need a Business or Enterprise plan. **Key types:** personal keys see the creator's own and shared notes. Workspace keys (admin-created) can be scoped to chosen spaces. Never create keys with the "delete" permission. Notes appear only after a summary exists. Workspace admins can switch off transcript access, in which case the connector must degrade to summaries and say so in the report. Granola's MCP server is per-user OAuth with no API keys, so it is a later option for true per-user access (see FR-R10). Source: Granola API docs, to be re-verified during the spike. |

**B. Data dictionaries**

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-D1 | **Auto-inferred dictionary.** From connected schemas plus uploaded documents (PDF, MD, DOCX, CSV, SQL), the system drafts table, column, event, join, and synonym descriptions. Each entry stores its source. | P0 | Every drafted entry shows source document and a confidence level. |
| FR-D2 | **Editable.** Steward can edit, approve, reject, or add entries in a table UI. | P0 | Edits are versioned with author and time. Approved entries override inferred ones. |
| FR-D3 | **Status.** Entries are Draft, Approved, or Deprecated. Agents use only Approved by default. | P0 | Admin can toggle "allow Draft" per deployment. Reports state which version was used. |
| FR-D4 | **Cross-source identity map.** Define how a user ID in one source matches others (key and rule). | P0 | Match rate is computed and displayed per pair of sources. |

**C. Metric definitions**

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-M1 | **Metric object.** Name, plain-language definition, formula or SQL, grain, filters, owner, source table, caveats, example value. | P0 | Metric cannot be Approved without a formula and owner. |
| FR-M2 | **Inference from documents.** Draft metrics like activation, churn, conversion from uploaded docs. | P0 | Drafts appear in a review queue. |
| FR-M3 | **Validate.** "Test metric" runs the formula and shows the result and sample. | P0 | Failed validation blocks approval. |
| FR-M4 | **Versioning and diff.** | P0 | Admin can view a diff and roll back. |
| FR-M5 | **Agent clarifications.** Clarification answers from PMs become suggested definitions for steward approval. | P1 | Suggestions appear in the queue with the originating run. |

**D. Users and RBAC**

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-R1 | **Authentication.** OIDC SSO (Okta, Entra, Google). Local login only for the first admin. | P0 | Users are created on first SSO login with no access until assigned. |
| FR-R2 | **Roles.** Admin, Steward, PM, Reviewer. | P0 | Permissions per role are visible in a matrix. |
| FR-R3 | **Per-user policy.** Admin grants access per user or group at four levels: connector, dataset (table, event group, ticket group), field, and action (run, view, export). | P0 | Given a user denied a field, when any agent runs on their behalf, then that field is never queried or returned. |
| FR-R4 | **Field masking.** Per field: show, hash, mask, or deny. | P0 | Masked values never reach the sandbox output or the LLM. |
| FR-R5 | **Policy-mimic gateway.** Every agent tool call carries the user's identity. The gateway computes the user's effective policy and enforces it before any connector call. Effective policy is the stricter of NeoCortex policy and source-side access (where available). | P0 | Negative test suite: 100% of denied calls blocked and logged. If NeoCortex allows but the source denies, the call is denied. |
| FR-R9 | **Database access mimic.** For each SQL connector the admin chooses a mode. **Impersonate:** queries run under a database role mapped to the user (examples: Snowflake roles with row access and masking policies, Databricks Unity Catalog grants, PostgreSQL and Redshift `SET ROLE` with row-level security, Athena through an assumed IAM role with Lake Formation permissions). **Mirror:** the gateway reads the user's grants and policies from the catalog and applies them itself. **Manual:** admin defines policy in NeoCortex only. Available modes depend on connector capability flags. | P0 | Given a user mapped to role R, when the agent queries a table R cannot read, then the query fails and the denial is audited. Impersonate mode works on PostgreSQL and Snowflake at minimum for the pilot. |
| FR-R10 | **External app access import.** For Mixpanel, Amplitude, Hotjar, Zendesk, Freshdesk, and Granola (whose workspace keys carry space scopes), the gateway fetches the user's roles and permissions when the vendor's MCP server or API exposes them, and loads them as a read-only "source policy". Where it does not, the connector shows "access settings not available" and only NeoCortex policy applies. | P0 | Admin sees per connector: policy source (imported or manual), last sync time, and unmapped users. Imported policy can be narrowed in NeoCortex, never widened. |
| FR-R11 | **User-to-source identity mapping.** Map each NeoCortex user to a database user or role and to accounts in external apps (email match by default, admin override). | P0 | Unmapped users get no access to that source. Admin sees a list of unmapped users. |
| FR-R6 | **Agent identity.** The agent has its own service identity, separate from users. Logs show both ("agent X on behalf of user Y"). | P0 | Audit entries always contain agent ID and user ID. |
| FR-R7 | **Policy preview.** "View as user" shows what that user's agent can reach. | P1 | Admin sees the effective permission tree. |
| FR-R8 | **Audit log.** Immutable, filterable by user, connector, time, and action. Exportable. | P0 | Every question, tool call, denied call, and admin change is logged. |

**E. Observability and evals (Langfuse)**

Build on Langfuse's own trace, dataset, and experiment features. Do not rebuild them. The admin panel adds SSO deep links and thin pages for creating datasets from runs.

| ID | Req | Pri | Acceptance criteria |
|---|---|---|---|
| FR-E1 | **Trace view.** Each run page in the admin panel links to its Langfuse trace: step timeline, tool calls, tokens, latency, cost. | P0 | Admin opens the trace from a run in one click. Non-admins cannot. |
| FR-E2 | **Eval datasets.** Admin saves any run as an item in a named dataset, or creates items by hand. An item holds: hypothesis, expected verdict, expected key numbers with tolerance, and expected sources. | P0 | Admin can create a dataset from 20 chosen runs in under 5 minutes. |
| FR-E3 | **Run an eval.** Admin picks a dataset and a configuration (model endpoint, prompt version, dictionary and metric version, thinking mode), runs it, and compares results with earlier runs. | P0 | Results show per-item scores and a side-by-side diff against a baseline. |
| FR-E4 | **Built-in scorers (deterministic).** Citation coverage, numeric match within tolerance, schema validity, PII leak check, RBAC leak check, run time, token cost. | P0 | Each scorer writes a score to the Langfuse trace. |
| FR-E5 | **Model-judged scorers.** Rubric scorers for verdict agreement and recommendation quality. Judge calibrated against a human-labelled subset before it is trusted. | P1 | Judge agreement with human labels is reported next to the scores. |
| FR-E6 | **Human review queue.** Admin or steward scores reports on a rubric. Scores are saved to Langfuse. | P1 | Reviewer sees the report and evidence side by side. |
| FR-E7 | **Regression gate.** Admin sets score thresholds. A change to model, prompt, or definitions shows pass or fail before promotion. | P1 | Failing eval blocks "promote" in the UI. |
| FR-E8 | **Eval isolation.** Evals run under a dedicated eval identity with the policy of a chosen role, so evals cannot widen access. | P0 | An eval run as role X never reads data role X cannot read. |

**Two stores, two jobs.** Langfuse is for observability and evals, and may be sampled or purged by retention rules. The audit log (FR-R8) stays in the NeoCortex database, is immutable, and records access decisions.

### 7.5 Security and privacy requirements

| ID | Req | Pri |
|---|---|---|
| FR-S1 | **PII redaction before the model.** Detect and redact names, emails, phones, IDs, card and account numbers in text from tickets, calls, and free-text fields, before data reaches any prompt. Configurable entity list and custom patterns. | P0 |
| FR-S2 | **Egress allow-list.** Outbound network is blocked except to: approved source systems, the Gemini API endpoint, and the Langfuse Cloud host. Nothing else, including OpenAI trace endpoints and third-party telemetry. Post-MVP (Phase 5) the model and Langfuse entries are removed and egress is fully closed. | P0 |
| FR-S3 | **Read-only enforcement.** SQL is parsed and only SELECT is allowed. Enforced row limits, statement timeouts, and a deny list of functions. Database users are read-only. | P0 |
| FR-S4 | **Sandboxed code execution.** Container with CPU, memory, and time limits and no network except the gateway. No file system access beyond a scratch folder. | P0 |
| FR-S5 | **Prompt injection defence.** Source text (tickets, transcripts) is treated as data. Tools cannot be called based on text found in data. | P0 |
| FR-S6 | **Encryption and retention.** TLS everywhere, encryption at rest, configurable retention for runs, traces, and cached extracts. | P0 |
| FR-S7 | **Redaction tests.** A red-team set of planted PII must show 0 leaks into prompt logs and Langfuse spans in CI. | P0 |
| FR-S8 | **Cloud-mode guard.** When the model or Langfuse endpoint is external, the app shows a persistent "cloud mode" banner and treats every connector as synthetic-only unless an admin marks it cloud-approved (FR-S9). | P0 |
| FR-S9 | **Data-flow disclosure and approval.** Before a connector with real data is cloud-approved, the admin sees what leaves the environment (redacted prompts and tool results to Google, redacted traces to Langfuse Cloud), the vendors' regions, and their retention and data-use terms, and must accept. Approval is per connector, logged, and revocable. | P0 |
| FR-S10 | **Minimise what leaves.** In cloud mode, send only aggregates, counts, and redacted excerpts to the model. Cap excerpt length and count per run. Use paid-tier or enterprise API terms that exclude training on customer data (confirm terms before any real-data pilot). | P0 |

### 7.6 Non-functional requirements

| Area | Target (assumption to validate) |
|---|---|
| Runtime | P50 report under 30 min, P90 under 60 min on pilot data sizes |
| Concurrency | 5 simultaneous runs for MVP, bounded by Gemini API rate limits (confirm limits for the account tier) |
| Hardware (MVP) | No GPU. App, gateway, sandbox, and database run on CPU only: a laptop for dev, a small cloud VM or container host for pilots. See section 11b. |
| Hardware (Phase 5) | Self-hosted Qwen3.8-27B needs one 80GB-class GPU for BF16 (about 54GB of weights), or one 24 to 48GB GPU for a 4-bit or 8-bit build (quality to be measured). Self-hosted Langfuse runs several services (database, ClickHouse, Redis, object storage). |
| Availability | Single-node, best effort. Admin sees clear status. |
| Deployment | Docker Compose for dev and MVP pilots. Helm chart for customer VPC in Phase 5. |
| Observability | Run traces, token and latency metrics per agent, connector error rates |
| Accessibility | WCAG 2.1 AA for both apps |

---

## 8. Architecture overview

```mermaid
flowchart TD
    PMUI[User app] --> API[API and auth: OIDC SSO]
    ADM[Admin panel] --> API
    ADM --> LF[Langfuse Cloud: traces, datasets, evals]
    API --> POL[Policy engine: roles, per-user policy, masking]
    API --> RUN[Run orchestrator: Agents SDK]
    RUN --> PLAN[Planner agent]
    PLAN --> CTX[(Context layer: dictionary, metrics, identity map)]
    PLAN --> SPEC[Specialist analyst agents as tools]
    SPEC --> CODE[Code writer: LLM via model layer]
    CODE --> SBX[Sandbox: Python and SQL, no network]
    SBX --> GW[Connector gateway]
    GW --> POL
    GW --> AUD[(Audit log)]
    GW --> SRC[SQL: Snowflake, Databricks, Athena, Redshift, Postgres. Mixpanel, Amplitude, Hotjar, Zendesk, Freshdesk, transcripts]
    SRC --> RED[PII redaction]
    RED --> SBX
    SBX --> SIZE[Sizing tools: deterministic math]
    SIZE --> WRITER[Report writer agent]
    WRITER --> VER[Verifier guardrail: citations and PII]
    VER --> REP[(Reports and evidence store)]
    RUN --> LF
    LLM[Model layer: Gemini 3.8 Flash in MVP, Qwen3.8-27B on vLLM in Phase 5] --- PLAN
    LLM --- SPEC
    LLM --- WRITER
```

**Component notes for the build**
- **Gateway is the only door to data.** Agents and sandboxes cannot reach connectors directly. The gateway checks policy for every call.
- **On-behalf-of in the MVP** means the gateway mimics each user's access. For databases it impersonates or mirrors the user's database role. For external apps it imports the user's roles when the vendor's MCP server or API exposes them, and otherwise falls back to NeoCortex-defined policy on a read-only service credential. The effective policy is always the stricter of the two.
- **Context layer** stores dictionary entries, metric definitions, identity map, and clarifications, all versioned. Retrieval into prompts is by explicit lookup of the metrics and tables named in the plan, with embedding search as a fallback.
- **Model layer.** MVP uses Gemini 3.8 Flash through Google's OpenAI-compatible endpoint. Keep one thin model-config module so the Phase 5 swap to self-hosted Qwen3.8-27B (27B dense, multimodal, Apache 2.0, 262K native context per its model card) needs no agent changes. The first spike must measure tool-call and code-writing quality on our eval set, and test tools plus structured output together.
- **Redaction sits before both cloud hops.** PII redaction runs before text reaches the model and before spans reach Langfuse Cloud.

**Core entities:** Org, User, Role, Policy, Connector, ExposedResource, DictionaryEntry, Metric, MetricVersion, IdentityMapRule, Run, RunStep, Query, EvidenceItem, Report, ReportVersion, Share, AuditEvent, ConnectorCapability, SourcePolicySnapshot, UserSourceMapping. Each Run stores its Langfuse trace ID. Eval datasets and experiments live in Langfuse.

---

## 9. Success metrics

| Type | Metric | Success | Stretch | Measured by |
|---|---|---|---|---|
| Leading | Hypotheses submitted per active PM per week | 2 | 4 | App events |
| Leading | Run completion rate | 85% | 95% | Run status |
| Leading | Reports with 100% cited numbers | 100% | 100% | Verifier log |
| Leading | Clarification acceptance (PM did not rewrite hypothesis after questions) | 70% | 85% | App events |
| Leading | Median run time | under 30 min | under 15 min | Run traces |
| Quality | Analyst blind review "would present" | 70% | 85% | Review sheet, 30 reports |
| Quality | Numeric accuracy vs. analyst-computed truth on seeded data | 95% | 99% | Eval harness |
| Security | Access-denial negative tests passed | 100% | 100% | CI |
| Security | PII leaks into prompts | 0 | 0 | CI red-team set |
| Lagging | Pilot companies that keep using it after 8 weeks | 3 of 5 | 4 of 5 | Usage |
| Lagging | PM-reported decision time (survey) | under 1 working day | under half a day | Survey vs. baseline |

---

## 10. Evaluation plan

1. **Seeded demo dataset** with known ground truth: a synthetic product with planted problems across every MVP source type (SQL, clickstream, feedback, tickets, calls), 20 labelled hypotheses (10 true, 5 false, 5 unanswerable).
2. **Automated checks:** numeric accuracy, citation coverage, schema parse rate, injection resistance, PII leakage, RBAC negative tests.
3. **Human review:** two analysts score 30 reports on correctness, insight, sizing logic, and clarity (1 to 5).
4. **Model check in week 1:** Gemini 3.8 Flash vs. one alternative model on the same harness, to confirm the choice and set reasoning-effort defaults. Re-run the same set on self-hosted Qwen3.8-27B in Phase 5 to quantify the quality gap before promising customers sovereignty.

---

## 11. Phasing and timeline (suggested)

| Phase | Weeks | Deliverable | Exit gate |
|---|---|---|---|
| 0. Spike | 1 to 2 | Gemini 3.8 Flash through the OpenAI-compatible endpoint, Agents SDK wired, Langfuse Cloud tracing with masking, one Postgres tool, sandbox proof, test of tools plus structured output | Model passes minimum tool-call and code quality bar on 10 prompts. No unredacted text in Langfuse. |
| 1. Foundations | 3 to 5 | Auth, RBAC, gateway, policy mimic on PostgreSQL, **connector wave 1:** PostgreSQL, Mixpanel, Zendesk, Hotjar (feedback API plus file import), Granola, audit log, PII redaction | Negative RBAC tests green |
| 2. Context layer | 6 to 7 | Dictionary and metric inference, editors, versioning, identity map | Steward can approve metrics end to end |
| 3. Analyst loop | 8 to 12 | Planner, specialists, code mode, sizing, report, evidence drawer, eval datasets and scorers in Langfuse, **connector wave 2:** Snowflake, Redshift, Amplitude, Freshdesk | Seeded-data numeric accuracy 95% |
| 4. Pilot hardening | 13 to 16 | **Connector wave 3:** Databricks, Athena. Export, run history, regression gate, cost dashboard, 2 design-partner pilots on cloud-approved connectors | Pilot success metrics tracked |
| 5. Sovereign deployment (post-MVP) | After pilots | Self-hosted Qwen3.8-27B on vLLM, self-hosted Langfuse, closed egress, Helm chart and Terraform, quality-gap report against Gemini on the eval set | Eval scores within an agreed gap of the cloud build. Egress test shows zero external calls. |

The MVP timeline is about 16 weeks, up from 14 because of the larger connector set. This is an estimate. Pilots can start after wave 1.

---

## 11b. MVP environment and cost plan (cloud model, no local GPU)

**Constraint:** The dev laptop has an Intel Core i5-8365U, 8GB RAM, integrated graphics, and about 100GB free disk. With the model and Langfuse both in the cloud, no GPU is needed. The laptop only runs the app.

**What runs where**
- **On the laptop:** backend, front-end dev server, a small PostgreSQL (also the first test connector), and the sandbox. Docker Desktop with WSL2 can take about 2GB, so cap its memory.
- **Gemini 3.8 Flash:** Google's API, through the OpenAI-compatible endpoint. Use a paid-tier key so customer data is not used for training (confirm the current terms).
- **Langfuse Cloud:** traces, datasets, experiments, and scores. Start on the free Hobby plan. Third-party sources list about 50K units a month, 2 users, and 30 days of retention. Confirm on Langfuse's pricing page. Two seats may be too few once an admin and a steward both build evals, and the paid Core plan is listed by third parties at about $29 a month.
- **Warehouses:** Use trial or dev tiers where offered (Snowflake, Databricks, Redshift, Athena) with the synthetic dataset. Confirm costs before enabling.

**Indicative model cost (estimates, confirm before budgeting)**

| Item | Figure | Source and caveat |
|---|---|---|
| Intro rate (to 31 Dec 2026) | About $0.75 input and $3.75 output per million tokens | Third-party listings. LiteLLM reports a 50% launch discount until 31 Dec 2026. Google's own price was not confirmed. |
| Standard rate from 1 Jan 2027 | Roughly double the intro rate (about $1.50 and $7.50) | Inferred from the discount, not an official figure. **Budget at this rate.** |
| One analyst run (about 200K input, 30K output tokens, incl. thinking) | About $0.3 to $0.6 | My estimate. Depends on how much thinking the run uses. |
| 100 dev runs | About $30 to $60 | Estimate. |
| One full eval pass over a 20-item dataset | About $6 to $12 | Estimate. Run evals deliberately, with a cap (FR-A14). |

**Langfuse units:** each run produces many spans plus scores. If a run produces about 60 units (my estimate), the free tier covers roughly 800 runs a month. Measure the real figure in week 1. Use sampling for non-eval traffic if needed.

**Switching to the sovereign build (Phase 5):** Change the model base URL and name, the Langfuse host, and the cloud-mode flag. No agent code changes.

---

## 12. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Gemini 3.8 Flash code and tool-call reliability below needs | Wrong or failed analyses | Week 1 model check. Typed SDK and short tool list. Retry and repair loop. Pluggable model. |
| Tools plus structured output fails on the Gemini endpoint | Broken agent steps | Test in the spike. Fallback: `submit_findings` tool, then a separate tool-free typed call. |
| Cloud MVP breaks the "data never leaves" promise | Lost trust, blocked pilots | Disclose clearly. Redact before both cloud hops. Per-connector cloud approval. Synthetic data by default. Phase 5 delivers sovereignty. |
| Intro pricing ends 31 Dec 2026 | Costs about double | Budget at standard rate. Spend caps (FR-A14). Cache prompts where the API supports it. |
| Numbers are right but the story is wrong | Loss of PM trust | Triangulation table, confidence rating, limitations section, human review in pilot. |
| Per-user enforcement is weaker than customers expect | Security review fails | Gateway enforcement, default-deny exposure, audit log, clear docs on what is enforced where. |
| Cross-source joins have low match rates | Weak sizing | Show match rate. Lower confidence automatically. Allow sizing per source. |
| API rate limits and long runs | Slow, queued, or failed runs | Concurrency limit, queueing, backoff, narrower tool use, smaller sub-prompts. |
| Prompt injection in tickets and transcripts | Data exposure | Data-only handling, tool allow-list by plan, output guardrails, red-team tests. |
| Ten connectors in the MVP | Schedule slip, shallow quality per connector | Shared SQL, clickstream, and support interfaces. Ship in three waves. Start pilots after wave 1. |
| Hotjar has no documented recordings API | Session-recording insight is thinner than promised | Scope Hotjar to feedback API plus metadata import. Verify before committing. Add Clarity or Fullstory if partners need richer data. |
| Source RBAC is not exposed by some vendors | Cannot fully mimic user access | Capability flags, stricter-of-two policy, clear "access settings not available" status. |
| Langfuse Cloud free-tier limits (units, seats, retention) | Evals or history cut off | Measure units per run in week 1. Sample non-eval traces. Move to a paid plan when needed. |
| Cloud-tuned prompts do not hold on a self-hosted model | Phase 5 quality gap | Keep model-specific tweaks in config. Run the eval set on self-hosted Qwen3.8-27B once on a rented GPU before Phase 5 starts, then again in Phase 5. |

---

## 13. Open questions

| # | Question | Owner | Blocking? |
|---|---|---|---|
| 1 | Which data may pilots send to Google and Langfuse Cloud? Do the Gemini API and Langfuse Cloud terms (training use, retention, region) satisfy design partners, or do we need a regional Google Cloud offering with enterprise terms? | Legal / Security / Product | Yes |
| 2 | Does Gemini 3.8 Flash meet the code and tool-call bar, including tools plus structured output together, and what are the account's rate limits? | Engineering | Yes |
| 3 | In practice, which engines support impersonation versus mirror mode (Snowflake, Databricks, Athena, Redshift, PostgreSQL), and which vendor MCP servers or APIs expose RBAC settings (Mixpanel, Amplitude, Hotjar, Zendesk, Freshdesk)? | Engineering | Yes |
| 4 | Does any Hotjar API or MCP server expose recordings or Insights data? If not, are feedback responses plus metadata import enough for pilots? | Product / Engineering | Yes |
| 5 | How should value be estimated when revenue data is absent (support cost per ticket, time saved)? | Data / Product | No |
| 6 | Retention defaults for runs, traces, and cached extracts per region (EU, US)? | Legal | No |
| 7 | Should reports be shareable outside the deployment (for example to execs without accounts)? | Product / Security | No |
| 8 | Pricing and packaging of the self-hosted deployment. | Product | No |
| 9 | Granola: which plan and key type will pilots use (personal or workspace key, which spaces), and have admins disabled transcript access? Do we also need the per-user MCP route for true on-behalf-of access? | Product / Engineering | No |
| 10 | Which Langfuse Cloud plan and region do we need (seats, units, retention), and does it support masking of span content as required? | Engineering | No |
| 11 | Phase 5: which GPU will sovereign customers have, does a 4-bit Qwen3.8-27B hold quality, and is self-hosted Langfuse acceptable or do they need a lighter option? | Engineering / Design partners | No |

---

## 14. Reference notes for the coding agent

- **Agents SDK pattern:** create `AsyncOpenAI(base_url="https://generativelanguage.googleapis.com/v1beta/openai/", api_key=<Gemini key>)`, wrap it in `OpenAIChatCompletionsModel(model="gemini-3.8-flash", openai_client=...)`, and pass it to each `Agent`. Read base URL, model name, and key from config so Phase 5 can point at vLLM. Disable the default OpenAI trace exporter and send masked spans to Langfuse Cloud. Redact PII before any text reaches the model or a span. Build eval datasets and scorers in Langfuse. Use `@function_tool` for connector and sizing tools, `output_type` for schemas, and input and output guardrails for checks.
- **Never trust model arithmetic.** Anything numeric is computed by a tool, stored with a query ID, and cited by ID in the report schema.
- **Default deny everywhere:** exposure, roles, egress.
- **Build order:** follow the phases in section 11. Do not start the report writer before the evidence store and citation model exist.
