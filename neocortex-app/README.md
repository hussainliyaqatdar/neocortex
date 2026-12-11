# NeoCortex (Phase 1: access control and connectors)

The NeoCortex agentic product analyst. A PM types a hypothesis and gets a cited report.
Phase 0 proved the build (OpenAI Agents SDK, Gemini 3.8 Flash, Langfuse Cloud, Granola). Phase 1 adds the access layer.
Spec: `../docs/NeoCortex_MVP_PRD.md`.

## What is real and what is scripted

| Part | Status |
|---|---|
| Agents SDK pipeline (planner, analyst, writer) | Real |
| Sign-in, users, roles, per-user policy | Real. Local email and password. Company SSO (OIDC) is not built yet |
| Policy gateway on every agent tool call | Real. Role plus per-user overrides plus connector exposure plus the source's own grants. The stricter always wins |
| Field masking (hash, mask, deny) | Real. Applied inside the SQL, including filters, so masked values cannot be probed |
| Audit log | Real. Append-only and hash-chained. Admin can verify the chain and export CSV |
| Connectors | Demo warehouse, PostgreSQL and Granola are real. Mixpanel, Zendesk and Hotjar are shown as planned |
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
- Scores: `citation_coverage` (0 to 1) and `verifier_passed` (boolean).
- Personal data is redacted twice, in the SDK and again at export. If a run used a source that is not approved for the cloud, only the structure of the trace is exported, never its content.
- `LANGFUSE_TRACING_ENVIRONMENT` defaults to `development` locally and `production` on Render. `APP_RELEASE` defaults to the git commit on Render.

Admin > Spike checks has a trace masking check, and `tests/test_tracing.py` captures real spans from a full run in memory.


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

## Admin

Same shell as the Ask page, at `/admin`:

- **Connectors**: add, test, enable or disable, rotate or revoke secrets, choose exposed tables and columns (default deny), approve a source for the cloud model.
- **Users and access**: create users, set a role, add per-user limits (actions, sources, tables, field masking), map a person to their database role, and preview exactly what their agent can reach.
- **Roles**: the permission matrix.
- **Audit log**: filter, expand details, verify the hash chain, export CSV.
- **Data dictionary**: switch between connected warehouses and their schemas. Each table has its own tab with a description, a Draft or Approved status, and per-column notes, PII flags and scope. **Data scope** picks the schema and table combinations agents may read (default deny). Agents write plain table names, so one name can come from one schema only. NeoCortex adds the schema to the SQL itself, so a same-named table in another schema can never be read by mistake. Agents analyse one warehouse at a time: use **Use for analysis** to pick it.
- **Metric definitions**: add business areas (Product, Marketing, Operations, Growth, Customer Support, and so on), each shown as a tab, and add metrics under them. Metric names are unique. Agents use approved metrics only. Someone without the approve permission can save drafts, and editing an approved metric's wording sends it back to Draft.
- **Spike checks** and **Traces and evals** carried over from Phase 0.

## Phase 0 spike checks (Admin > Spike checks)

Deterministic checks (always run): SQL guard, read-only database, sandbox, redaction, trace masking, verifier, Granola contract.
Model checks (need `GEMINI_API_KEY`): tool round trip, structured output, and tools plus JSON schema in one request.
The last one tests the known Gemini risk. The pipeline already splits tool use from structured output, so either result is safe.

## Deploy on Render

1. Push to GitHub. The repo root holds `render.yaml`, and the app lives in `neocortex-app/` (the blueprint sets `rootDir`).
2. In Render choose New > Blueprint, pick the repo. `render.yaml` creates one free web service and generates `SECRET_KEY`.
3. In the service Environment tab set `ADMIN_EMAIL` and `ADMIN_PASSWORD` (your first admin), and optionally `GEMINI_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`.
   If you skip the admin variables, the first person to open the site creates the admin, so do that straight away.
4. Open the service URL, sign in, then run Admin > Spike checks. Add the Granola key under Admin > Connectors, not in the environment.

Notes:
- The free web tier sleeps when idle and has an ephemeral disk. Without a Postgres database for app state, users, connectors and the audit log reset on redeploy.
  `render.yaml` has a commented block for a free Postgres (it expires after about 30 days). Do not change `SECRET_KEY` later, or saved connector secrets become unreadable.
- `MAX_RUNS_PER_DAY` caps live Gemini runs (default 30) to bound cost.
- Do not set `DEMO_USERS` on a shared deployment.

## Known limits

- No company SSO yet. Sign-in is local email and password with login throttling and 12-hour sessions.
- Login throttling is per server process, so it resets on restart and is not shared across instances.
- The Python sandbox is process-level restriction, not container isolation.
- Redaction removes names only if they are in the known-names list. Presidio NER is later.
- Mirror and impersonate modes are tested on PostgreSQL only. Mixpanel, Zendesk and Hotjar connectors are not built.
- Run history is kept in the app database. Agent-side audit entries cover schema reads, SQL, call searches, the Python sandbox and findings submission.
- Gemini price in the cost estimate is a configurable assumption (`COST_IN_PER_M`, `COST_OUT_PER_M`).
