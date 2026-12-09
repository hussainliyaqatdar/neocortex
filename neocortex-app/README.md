# NeoCortex Phase 0 prototype

A working prototype of the NeoCortex agentic product analyst. A PM types a hypothesis and gets a cited report.
It exists to spike-test the build (OpenAI Agents SDK, Gemini 3.8 Flash, Langfuse Cloud, Granola) and to review the UI.
Spec: `../NeoCortex_MVP_PRD.md` (Phase 0).

## What is real and what is scripted

| Part | Status |
|---|---|
| Agents SDK pipeline (planner, analyst, writer) | Real |
| SQL tool, read-only guard, role policy, PII redaction, sandboxed Python, number verifier | Real |
| Granola connector | Fixture notes by default. Live REST client is built but untested against a real account until you set `GRANOLA_API_KEY` |
| Model | Scripted demo model with no key. Gemini 3.8 Flash when `GEMINI_API_KEY` is set |
| Langfuse tracing | Off with no keys. Langfuse Cloud when both keys are set |
| Data | Synthetic "NovaCart" dataset with a planted shipping-fee problem and known ground truth |
| Admin panel | Read-only views plus the spike checks. Editing is Phase 1 |

Demo mode only knows two hypotheses (shipping cost, coupon codes). Anything else returns an honest "Inconclusive".
Open-ended hypotheses need the Gemini key.

## Run locally

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. Use the "Acting as" switch (top right) to try the three roles. Admin opens `/admin`.
Copy `.env.example` to `.env` to add keys. Run tests with `.venv\Scripts\python.exe -m pytest -q`.

## Phase 0 spike checks (Admin > Spike checks)

Deterministic checks (always run): SQL guard, read-only database, sandbox, redaction, trace masking, verifier, Granola contract.
Model checks (need `GEMINI_API_KEY`): tool round trip, structured output, and tools plus JSON schema in one request.
The last one tests the known Gemini risk. The pipeline already splits tool use from structured output, so either result is safe.

## Deploy on Render

1. Push to GitHub. The repo root holds `render.yaml`, and the app lives in `neocortex-app/` (the blueprint sets `rootDir`).
2. In Render choose New > Blueprint, pick the repo. `render.yaml` creates one free web service.
3. In the service Environment tab, paste `GEMINI_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and optionally `GRANOLA_API_KEY`.
   Render generates `ACCESS_CODE`. Read it there and share it only with reviewers.
4. Open the service URL, enter the access code, then run Admin > Spike checks.

Notes:
- The free tier sleeps when idle (first load is slow) and has an ephemeral disk, so run history resets on redeploy.
- `MAX_RUNS_PER_DAY` caps live Gemini runs (default 30) to bound cost.
- Postgres is not required. The SQL tool defaults to a seeded SQLite file. The Postgres path (`DATA_DATABASE_URL`) is implemented but has not been tested yet.

## Known Phase 0 limits

- The Python sandbox is process-level restriction, not container isolation (Phase 1).
- Redaction removes names only if they are in the known-names list. Presidio NER is Phase 1.
- Roles are simulated with a header. Real sign-in and on-behalf-of identity are Phase 1.
- Gemini price in the cost estimate is a configurable assumption (`COST_IN_PER_M`, `COST_OUT_PER_M`).
