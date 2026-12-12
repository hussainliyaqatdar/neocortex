# NeoCortex (Phase 3: analyst loop)

The NeoCortex agentic product analyst. A PM types a hypothesis and gets a cited report.
Phase 0 proved the build (OpenAI Agents SDK, Gemini 3.8 Flash, Langfuse Cloud, Granola). Phase 1 added the access layer.
Phase 3 adds a team of specialist agents, code mode, evals, and five data sources connected by OAuth.
Spec: `../docs/NeoCortex_MVP_PRD.md`.

## What is real and what is scripted

| Part | Status |
|---|---|
| Agents SDK pipeline | Real. Planner, a lead analyst that calls specialists (transactions, usage, support and feedback, calls, sizing), then a writer and a verifier |
| Code mode | Real. Specialists write Python that reads data through the gateway. Rows stay in the script and only summaries reach the model |
| Sign-in, users, roles, per-user policy | Real. Local email and password. Company SSO (OIDC) is not built yet |
| Policy gateway on every agent tool call | Real. Role plus per-user limits (actions, sources) plus connector exposure plus the source's own grants. The stricter always wins |
| Column protection | Roles hide customer names and emails from non-admins, inside the SQL. Anything finer is set by the database admin on the connector's credentials |
| Audit trail | Real. Append-only and hash-chained. Shown on each analysis. The full log can be verified and exported through the admin API |
| Connectors | Demo warehouse, PostgreSQL, Snowflake, Mixpanel, Amplitude, Zendesk, Hotjar and Granola are built. The five OAuth ones are tested against a fake vendor only, never a real account. Redshift, Freshdesk, Databricks and Athena are shown as planned |
| Connector secrets | Encrypted at rest (Fernet) and never returned by the API |
| PostgreSQL access modes | Manual, mirror (applies the database's own grants) and impersonate (runs as the user's database role, so row-level security applies). Tested against a real embedded Postgres |
| Model | Scripted demo model with no key. Gemini 3.8 Flash when `GEMINI_API_KEY` is set |
| Langfuse tracing | Off with no keys. Langfuse Cloud when both keys are set |
| Data | Synthetic "NovaCart" dataset with a planted shipping-fee problem and known ground truth |

Demo mode only knows two hypotheses (shipping cost, coupon codes). Anything else returns an honest "Inconclusive".

### Tracing (Langfuse)

Set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` in `.env` and restart. Each analysis run becomes one trace named `test-hypothesis`:

- Agent, model and tool spans are nested under it by the OpenInference OpenAI Agents integration. Every model call is its own generation with model name, token counts and role-labeled messages.
- Tool spans carry the gateway decision (allow or deny, tables, masked columns, rows). Denied calls show as warnings.
- The trace has a pseudonymous user id (never an email), the environment, the release, and the run id, role and model as metadata. Failed runs are marked ERROR.
- Scores: `citation_coverage` (0 to 1), `verifier_passed`, `schema_valid`, `no_pii`, `no_access_leak` (boolean) and `run_time_seconds`.
- Personal data is redacted twice, in the SDK and again at export. If a run used a source that is not approved for the cloud, only the structure of the trace is exported, never its content.
- `LANGFUSE_TRACING_ENVIRONMENT` defaults to `development` locally and `production` on Render. `APP_RELEASE` defaults to the git commit on Render.

Settings > Spike checks has a trace masking check, and `tests/test_tracing.py` captures real spans from a full run in memory.


## Connect a source with OAuth

An admin does this once per source under **Settings > Connectors**. Each card shows the steps for that vendor and the
redirect URL to register.

| Source | How NeoCortex signs in | What you need | What agents can read |
|---|---|---|---|
| Mixpanel | OAuth with PKCE through Mixpanel's MCP server | Region (US, EU, IN). The app registers itself. An org admin may need to turn MCP on | A fixed list of read-only MCP tools |
| Amplitude | OAuth with PKCE through Amplitude's MCP server | Region (US, EU). The app registers itself. Amplitude's docs list MCP for Enterprise plans | A fixed list of read-only MCP tools |
| Zendesk | OAuth authorization code with PKCE | Subdomain, plus an OAuth client you create in Zendesk (scope `read`) | Ticket search, only the fields you list. Never the requester |
| Snowflake | OAuth authorization code with PKCE | Account, warehouse, database, a read-only role and a security integration (the card shows the SQL) | One SELECT at a time, through the same SQL guard as PostgreSQL. Admin roles are refused |
| Hotjar | OAuth client credentials (no browser step) | Client id, client secret, site id | Survey responses. The API serves no session recordings |

- Mixpanel and Amplitude REST APIs have no OAuth, which is why they go through their MCP servers.
- Tokens are encrypted with `SECRET_KEY`, never returned by the API, refreshed automatically and revoked on disconnect where the vendor allows it.
- A token is tied to the account and client it was issued for. Changing either drops it.
- The redirect URL uses `PUBLIC_BASE_URL` (on Render, the service URL is picked up automatically). Without it, only localhost works.
- **The connection reads as the person who approved it.** Every NeoCortex user who has that source switched on sees what that vendor account can see. Approve with a least-privilege account.
- Approve a source for the cloud model on its card before its content is included in Langfuse traces.
- Hotjar's official API pages could not be read while this was built, so the Hotjar calls follow third-party summaries. Check them on your first real connection.

## Run locally

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first visit shows "Set up your workspace" where you create the first admin.
For a quick tour with sample users, put `DEMO_USERS=1` and a `DEMO_PASSWORD` in `.env` (see `.env.example`). That creates an admin, a PM and a limited PM.
If you leave `DEMO_PASSWORD` empty, a random one is printed once in the server log.
Run tests with `.venv\Scripts\python.exe -m pytest -q`. The Postgres tests start their own embedded server and skip if it cannot start.

## Input check and audit trail

Before an analysis starts, the input must read as a product hypothesis. Questions with no proposed cause, data requests, feature requests, small talk, off-topic claims and attempts to instruct the agent are refused, with the reason and, when the model can infer one, a suggested rewrite. Nothing is queried for a refused input. Rules block obvious junk, then a small model call decides. Without a model key, keyword rules decide alone and are much less reliable. If the model cannot be reached, the input is let through.

Score the check against the labelled cases in `evals/hypothesis_cases.yaml`:

```powershell
.venv\Scripts\python.exe -m evals.run_hypothesis_eval
```

### Analysis evals

`evals/analysis_cases.yaml` holds four cases on the seeded data. It is a draft: a person has not reviewed the expected answers.

```powershell
.venv\Scripts\python.exe -m evals.run_analysis_eval
.venv\Scripts\python.exe -m evals.run_analysis_eval --langfuse
```

The first prints scores: verdict, honest confidence, named gaps, citation coverage, schema validity, personal data, access leaks and numeric accuracy against `data/ground_truth.json` (gate 0.95). It uses a throwaway app database. The second also creates the dataset `neocortex-analysis-v0` and records an experiment in your Langfuse project.
With a Gemini key the run uses the real model and costs money. Every live trace also gets the scores `schema_valid`, `no_pii`, `no_access_leak` and `run_time_seconds`.

Each analysis has an **Audit** tab with every step taken for it: who asked, which tools ran, what was allowed or denied. Admins and reviewers switch the history to **Everyone** to open other people's analyses. Sign-ins and admin changes are still logged, with no screen: use `/api/admin/audit`, `/api/admin/audit/export.csv` and `/api/admin/audit/verify`.

## Settings

Open **Settings** under your name at the bottom left of the Ask page (`/admin`):

- **Connectors**: add, test, enable or disable, rotate or revoke secrets, choose exposed tables and columns (default deny), approve a source for the cloud model.
- **Users and access**: create users, set a role, add per-user limits (actions, sources), map a person to their database role, and preview exactly what their agent can reach. Table and column access is not set here: the database admin controls it through the privileges of the credentials set under Connectors. Per-person database grants apply only in impersonate or mirror mode, with the person mapped to a database role.
- **Roles**: the permission matrix.
- **Data dictionary**: every table of a connected warehouse in one list, with a warehouse and schema switch. Click a table to open its drawer: description, Draft or Approved status, and per-column notes, PII flags and scope. **Data scope** picks the schema and table combinations agents may read (default deny). Agents write plain table names, so one name can come from one schema only. NeoCortex adds the schema to the SQL itself. Agents analyse one warehouse at a time: use **Use for analysis** to pick it.
- **Metric definitions**: business areas as tabs, with metrics under each. Metric names are unique. Agents use approved metrics only. Editing an approved metric's wording without the approve permission sends it back to Draft.
- **Drafting a table's dictionary** (Data dictionary, open a table): **Draft from database sample** reads 100 rows with a read-only SELECT query, **Upload dictionary** takes a dictionary, a document or an export of that table. A dictionary can only be drafted for a table in a connected, enabled warehouse, and a file about another table is refused. With data, the model drafts descriptions from a per-column summary, never the rows. Values are withheld for columns that look like personal data. Drafts wait for approval as usual. Needs a model key.
- **Uploading existing documents** (admin or steward, on both pages): PDF, XLSX, XLS, PPTX, PPT, DOCX, CSV, TSV, TXT, MD, YAML and JSON, up to 50 MB (YAML and JSON up to 3 MB). Up to 50,000 rows are read from a spreadsheet or CSV, and a model reads the first 120,000 characters of other files. Spreadsheets, CSV, YAML and JSON with recognisable headers are read on the server with no model. Other files need a model key: the text is redacted, then sent to the model. Everything becomes a draft that a person approves or rejects, and agents never see drafts. Files are not stored. If a warehouse is not approved for the cloud model, its table names are never sent to it. Scanned (image-only) pages are not read.
- **Spike checks** and **Traces and evals** carried over from Phase 0.

## Phase 0 spike checks (Settings > Spike checks)

Deterministic checks (always run): SQL guard, read-only database, sandbox, redaction, trace masking, verifier, Granola contract.
Model checks (need `GEMINI_API_KEY`): tool round trip, structured output, and tools plus JSON schema in one request.
The last one tests the known Gemini risk. The pipeline already splits tool use from structured output, so either result is safe.

## Deploy on Render

1. Push to GitHub. The repo root holds `render.yaml`, and the app lives in `neocortex-app/` (the blueprint sets `rootDir`).
2. In Render choose New > Blueprint, pick the repo. `render.yaml` creates one free web service and generates `SECRET_KEY`.
3. In the service Environment tab set `ADMIN_EMAIL` and `ADMIN_PASSWORD` (your first admin), and optionally `GEMINI_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`.
   If you skip the admin variables, the first person to open the site creates the admin, so do that straight away.
4. Open the service URL, sign in, then run Settings > Spike checks. Add the Granola key under Settings > Connectors, not in the environment.

Notes:
- The free web tier sleeps when idle and has an ephemeral disk. Without a Postgres database for app state, users, connectors and the audit log reset on redeploy.
  `render.yaml` has a commented block for a free Postgres (it expires after about 30 days). Do not change `SECRET_KEY` later, or saved connector secrets become unreadable.
- `RUN_TIMEOUT_S` stops an analysis that takes too long (default 600 seconds).
- `MAX_RUNS_PER_DAY` caps live Gemini runs (default 30) to bound cost. A run with all specialists made 20 to 40 model calls in testing.
- Do not set `DEMO_USERS` on a shared deployment.

## Known limits

- No company SSO yet. Sign-in is local email and password with login throttling and 12-hour sessions.
- Login throttling is per server process, so it resets on restart and is not shared across instances.
- The Python sandbox is process-level restriction, not container isolation.
- Data from Mixpanel, Amplitude, Zendesk and Hotjar is not filtered per table or column. The controls are the vendor account's own permissions, the per-user source switch and redaction.
- Two report rules are enforced in code: a missing source caps confidence at Medium, and an Inconclusive or Not supported verdict has no size.
- The verifier checks that each number appears in the result it cites. It does not check that the query behind it was the right one.
- Sizing follows one fixed method, but the model still writes the script, so figures can differ between runs.
- Not built from Phase 3: Redshift and Freshdesk connectors, clarifying questions and an editable plan, thumbs up or down, resuming a run.
- Redaction removes names only if they are in the known-names list. Presidio NER is later.
- Mirror and impersonate modes are tested on PostgreSQL only. Mixpanel, Zendesk and Hotjar connectors are not built.
- Run history is kept in the app database. Agent-side audit entries cover schema reads, SQL, call, ticket, survey and analytics reads, the Python sandbox and findings submission.
- Gemini price in the cost estimate is a configurable assumption (`COST_IN_PER_M`, `COST_OUT_PER_M`).
