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
| Sign-in, users, roles, per-user policy | Real. Local email and password, set from an emailed link. Company SSO (OIDC) is not built yet |
| Organizations | Real. Each has its own people, connectors, dictionary, metrics, analyses and audit log |
| Internal panel | Real. NeoCortex's team manages organizations and agent prompts, and reads traces and evals |
| Policy gateway on every agent tool call | Real. Role plus per-user limits (actions, sources) plus connector exposure plus the source's own grants. The stricter always wins |
| Column protection | Roles hide customer names and emails from non-admins, inside the SQL. Anything finer is set by the database admin on the connector's credentials |
| Audit trail | Real. Append-only and hash-chained. Shown on each analysis. The full log can be verified and exported through the admin API |
| Connectors | Demo warehouse, PostgreSQL, Snowflake, Mixpanel, Amplitude, Zendesk, Hotjar and Granola are built. The five OAuth ones are tested against a fake vendor only, never a real account. Redshift, Freshdesk, Databricks and Athena are shown as planned |
| Data model | Real. Keys, joins, events and metrics inferred from a warehouse and its instrumentation code. See below |
| Connector secrets | Encrypted at rest (Fernet) and never returned by the API |
| PostgreSQL access modes | Manual, mirror (applies the database's own grants) and impersonate (runs as the user's database role, so row-level security applies). Tested against a real embedded Postgres |
| Model | Scripted demo model with no key. NVIDIA Nemotron when `NVIDIA_API_KEY` is set, otherwise Gemini 3.8 Flash when `GEMINI_API_KEY` is set |
| Sample warehouse and ontology engine | Optional. `python ../engine/setup.py` loads Wide World Importers and starts NVIDIA Auto Ontology. It replaces the built-in demo warehouses. See [engine/README.md](../engine/README.md) |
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

Customers do not see traces. The internal panel links each analysis to its trace.
Spike checks (in the internal panel) include a trace masking check, and `tests/test_tracing.py` captures real spans from a full run in memory.


## Data model

**Settings > Data model** infers the semantic model of a connected warehouse. The data stays in the warehouse and is queried live. NeoCortex stores meaning only: entities, keys, joins, column descriptions, category labels, event meanings and metric formulas.

| Step | How |
|---|---|
| Keys and joins | Declared keys first. Otherwise worked out from names and checked against the values, with a confidence and the reason |
| Events | Found in the events table of the warehouse, then matched to the tracking calls in your code |
| Metrics | A formula each, kept only if the query runs. **Run now** gives the live value |
| Wording | Rules with no model key. With a key, the model words descriptions and proposes more metrics. It never decides a key or a join |
| Review | Everything is a draft. A later run never overwrites what a person approved or edited |

Only tables shared with NeoCortex (**Connections > the warehouse > Data scope**) are read. For a warehouse other than the demos, the model is used only after the warehouse is approved for the cloud model.

### Connect your code

To explain events, choose **Connect GitHub** and give a [fine-grained token](https://github.com/settings/personal-access-tokens/new) for that one repository with **Contents: Read-only**. A public repository needs no token.

- Only GET requests are made. A classic token that can write is refused. GitHub does not report what a fine-grained token may do, so create it read-only.
- The code is read in memory, never written to disk or run. A few lines around each tracking call are kept, with likely secrets and personal data removed.
- Those lines go to the model only if you allow it for that repository.
- Recognised calls: `track`, `trackEvent`, `logEvent`, `capture` and `gtag('event', ...)`, including names held in constants. A quoted event name that also appears in the warehouse is matched too.

### Demo

Add **ACME insurance demo warehouse** under Connectors, then open Data model. It holds the [data.world benchmark data](https://github.com/datadotworld/cwd-benchmark-data) (Apache 2.0) plus synthetic app events, and reads a made-up sample app in `app/demo_data/acme_app` until you connect a repository.

Score the inferred model against the benchmark's own keys and queries:

```powershell
.venv\Scripts\python.exe evals\run_ontology_eval.py
```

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

### The Analysis workspace (front end)

The page at `/` is a React app built on [assistant-ui](https://www.assistant-ui.com). The source is in `web/`. The built files are in `app/static/ask/` and are committed, so deploying needs no Node step. After you change anything in `web/`, rebuild and commit the result:

```
cd web
npm install
npm run build      # type-checks, then writes app/static/ask/
npm run dev        # optional: hot reload on :5173, proxies /api to the backend on :8000
```

Sign-in, set-password and the admin and internal pages still use the plain scripts in `app/static/` (`common.js`, `admin.js`, `internal.js`).

## Organizations, invitations and passwords

- Every person belongs to one organization, and an email address can have one account. An organization sees only its own data.
- Existing data moves into a default organization the first time this version starts.
- Admins invite people under **Settings > Users and access**. The internal panel does the same for any organization. Nobody types a password for someone else.
- An invitation link works once and lasts 7 days. **Forgot password?** on the sign-in screen sends a link that lasts 1 hour. It gives the same answer whether or not the account exists.
- If an invitation cannot be emailed, the person who sent it gets the link to pass on. Reset links are never shown to anyone.
- The demo data can be added to a new organization. The platform Granola key is used by the default organization only.

### Email

| Setup | What happens |
|---|---|
| `RESEND_API_KEY` and `MAIL_FROM` | Sent through Resend's API. `MAIL_FROM` needs a domain verified in Resend |
| `SMTP_HOST` and related settings | Sent over SMTP with TLS. Render's free plan blocks SMTP ports |
| Nothing, on localhost | Written to `data/outbox/`. Open the file to get the link |
| Nothing, on a server | Not sent. Invitations show the link to the person inviting, and password reset is unavailable |

Links use `PUBLIC_BASE_URL` (on Render, the service URL is picked up automatically). Without it, only localhost links are built.

## Internal panel

For NeoCortex's engineering team, at `/internal`. Set `INTERNAL_ADMIN_EMAIL` to an address that has no other account,
restart, then use **Forgot password?** with that address (or also set `INTERNAL_ADMIN_PASSWORD`). Invite the rest of the
team from inside the panel. Internal accounts have no access inside customer organizations.

- **Organizations**: create them, invite their users, set roles, disable accounts.
- **Internal team**: invite colleagues.
- **Agent prompts**: edit the instructions behind each agent. Each save is a new version, applies to every organization from the next analysis, and can be undone. Access rules and number checks are code, so a prompt cannot widen access. The scripted demo model ignores prompts.
- **Traces and evals**: status, scores, cost and trace link of each analysis. Reports and evidence are not shown. The hypothesis is shown with personal data redacted, and withheld if a source was not approved for the cloud.
- **Spike checks**: see below.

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

Open **Settings** under your name at the bottom left of the Analysis page (`/admin`):

- **Connectors**: add, test, enable or disable, rotate or revoke secrets, choose exposed tables and columns (default deny), approve a source for the cloud model.
- **Users and access**: invite users, set a role, add per-user limits (actions, sources), map a person to their database role, and preview exactly what their agent can reach. Table and column access is not set here: the database admin controls it through the privileges of the credentials set under Connectors. Per-person database grants apply only in impersonate or mirror mode, with the person mapped to a database role.
- **Roles**: the permission matrix.
- **Data dictionary**: every table of a connected warehouse in one list, with a warehouse and schema switch. Click a table to open its drawer: description, Draft or Approved status, and per-column notes and PII flags. It shows what is in scope. Scope is set under **Connections**. Agents analyse one warehouse at a time: use **Use for analysis** to pick it.
- **Data scope** (**Connections**, open a warehouse): tick the tables and columns agents may read (default deny). Regular expressions, such as `_archive$`, hide tables even when ticked, including ones added later. Agents write plain table names, so one name can come from one schema only. NeoCortex adds the schema to the SQL itself.
- **Metric definitions**: business areas as tabs, with metrics under each. Metric names are unique. Agents use approved metrics only. Editing an approved metric's wording without the approve permission sends it back to Draft.
- **Drafting a table's dictionary** (Data dictionary, open a table): **Draft from database sample** reads 100 rows with a read-only SELECT query, **Upload dictionary** takes a dictionary, a document or an export of that table. A dictionary can only be drafted for a table in a connected, enabled warehouse, and a file about another table is refused. With data, the model drafts descriptions from a per-column summary, never the rows. Values are withheld for columns that look like personal data. Drafts wait for approval as usual. Needs a model key.
- **Uploading existing documents** (admin or steward, on both pages): PDF, XLSX, XLS, PPTX, PPT, DOCX, CSV, TSV, TXT, MD, YAML and JSON, up to 50 MB (YAML and JSON up to 3 MB). Up to 50,000 rows are read from a spreadsheet or CSV, and a model reads the first 120,000 characters of other files. Spreadsheets, CSV, YAML and JSON with recognisable headers are read on the server with no model. Other files need a model key: the text is redacted, then sent to the model. Everything becomes a draft that a person approves or rejects, and agents never see drafts. Files are not stored. If a warehouse is not approved for the cloud model, its table names are never sent to it. Scanned (image-only) pages are not read.

## Phase 0 spike checks (internal panel > Spike checks)

Deterministic checks (always run): SQL guard, read-only database, sandbox, redaction, trace masking, verifier, Granola contract.
Model checks (need `GEMINI_API_KEY`): tool round trip, structured output, and tools plus JSON schema in one request.
The last one tests the known Gemini risk. The pipeline already splits tool use from structured output, so either result is safe.

## Deploy on Render

1. Push to GitHub. The repo root holds `render.yaml`, and the app lives in `neocortex-app/` (the blueprint sets `rootDir`).
2. In Render choose New > Blueprint, pick the repo. `render.yaml` creates one free web service and generates `SECRET_KEY`.
3. In the service Environment tab set `ADMIN_EMAIL` and `ADMIN_PASSWORD` (your first admin), and optionally `GEMINI_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`.
   If you skip the admin variables, the first person to open the site creates the admin, so do that straight away.
4. For invitations and password resets, set `RESEND_API_KEY` and `MAIL_FROM`. For the internal panel, set `INTERNAL_ADMIN_EMAIL`.
5. Open the service URL and sign in. Run Spike checks in the internal panel. Add the Granola key under Settings > Connectors, not in the environment.

Notes:
- The free web tier sleeps when idle and has an ephemeral disk. Without a Postgres database for app state, users, connectors and the audit log reset on redeploy.
  `render.yaml` has a commented block for a free Postgres (it expires after about 30 days). Do not change `SECRET_KEY` later, or saved connector secrets become unreadable.
- `RUN_TIMEOUT_S` stops an analysis that takes too long (default 600 seconds).
- `MAX_RUNS_PER_DAY` is an optional cap on live Gemini runs for the whole deployment. It is off by default (0). A run with all specialists made 20 to 40 model calls in testing, so set a cap on a public deployment. Per-account limits will follow pricing.
- Do not set `DEMO_USERS` on a shared deployment.

## Known limits

- No company SSO yet. Sign-in is local email and password with login throttling and 12-hour sessions.
- One organization per person. Organizations cannot be deleted.
- Agent prompts are shared by all organizations.
- There is no second sign-in factor, including for internal accounts.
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
- Data model: joins come from declared keys and column names. Columns that join under different names show as open questions, and cannot yet be linked by hand.
- Data model: inference counts the distinct values of every shared column. On very large tables this costs warehouse time.
- Data model: relationships and event meanings are shown and reviewed, but the analysis agents do not read them yet. They do read approved descriptions and metric definitions.
