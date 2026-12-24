# Status

## Claimed-item memory plan

The separate item store and a durable post-screening item outbox are implemented
and tested offline. Screened live claims queue their item snapshots before the
decision; a failed write stays pending for `uv run -m agent.reconcile`.
Screened-out, unchecked and evaluation claims do not queue or search items.
The claim graph retrieves earlier items for the same customer before the model
decides, with customer-bound follow-up search tools. Searches are approximate;
category and claimed-amount bounds are checked separately. PostgreSQL
integration requires a disposable test URL.
`UNDERCOVER_ITEM_MEMORY_INDEX`
selects a separate existing S3 Vectors index and requires all five existing
`UNDERCOVER_MEMORY_*` settings. The item index must use the same embedding
model, dimension and distance metric as the configured endpoint. The agent
role needs S3 read/write/delete on the dedicated customer item prefix,
S3 Vectors put/query/get/delete on the item index, and SageMaker endpoint
invocation; these permissions do not replace customer authorization.
Superseded published snapshots are removed; failed unpublished snapshots may
leave unreachable objects and vectors and need a future safe cleanup process.
No live AWS resources have been created or tested for this feature.
Offline tests cover a two-claim decision, separate summary and item indexes,
customer isolation, screening, recovery and the handler activity warning.
Python and TypeScript checks, isolated server/context imports and Cypress
component tests passed. `npm run check` stopped at two existing Playwright
assertions expecting gross rather than net payouts ($420 vs $370 and $3,800
vs $3,750). The separately run durable suite has one matching $3,800 vs
$3,750 failure. Seven PostgreSQL integration tests were skipped without a
disposable `POSTGRES_INTEGRATION_TEST_URL`; live AWS/model verification remains
separate.

Historical claims are **not automatically backfilled**. With the backend
running and the agent API key, OpenRouter screening credentials, and all memory
settings configured in `.env`, an authorized operator can explicitly run a
small batch:

```sh
uv run --env-file .env -m agent.item_backfill --limit 5 --confirm-costs
uv run --env-file .env -m agent.reconcile
```

Screening can make up to three paid model calls per claim; reconciliation can
incur embedding, S3 and S3 Vectors charges. The batch limit is 1-50. The
backfill output reports `queued`, `empty`, `flagged`, `failed`, `remaining`
and `pending_items` counts; pending items include normal claim work, not only
backfill. Re-run batches and reconciliation as needed. Failed claims are
retried, but flagged and empty claims are not automatically reconsidered.
A 30-minute exclusive lease prevents overlapping backfills; an interrupted
process may need to wait for expiry. Successfully screened items become
searchable only after reconciliation succeeds. Historical coverage remains
incomplete until the operator has processed and reconciled the eligible
claims, and flagged or failed claims remain excluded.

## Customer identity plan (in progress)

The handler-only customer-identity API, queue column and claim detail panel are
implemented. Focused API, dashboard, Cypress and customer Playwright tests pass;
both pages were checked in light and dark mode at a narrow width. PostgreSQL
verification was skipped without a disposable test URL. `npm run check` fails
in two existing Playwright payout assertions that expect gross amounts instead
of payments after the current $50 deductible; the durable suite has the same
issue in one test.

## Context plan (in progress)

Done and tested offline: the context MCP server, documents/plans seeded into the
database, the section-14 decision record (calculation match, maker, manual
version), the Gateway hold route, and the agent's context tools, Gateway route
and refusal handling (stand-in tested), plus the Phase 4 agent memory (S3 store,
queued tasks, save node, `search_memory`, `agent.reconcile`), all tested with stub
AWS clients. The dashboard shows a "Context used" panel with file, system, owner and review
date, the decision maker, manual version and calculation, and a Gateway-refusal
notice on held claims (component tests only; Playwright not run). `npm run seed`
reloads the database from `data/` and `context/`. `labs/week3day3.ipynb` Part 4-6 now use the S3 memory with SageMaker
(`labs/week3day3_memory.py`, offline-tested with stub clients). Not done: Playwright/Cypress runs
and any live Gateway/AWS/SageMaker check.

## Week 3 S3 memory replacement

The S3 memory replacement is in progress, not deployed. A standalone lab
prototype and offline tests exist, and the Day 3-5 product briefs describe
the intended S3-based memory. `labs/week3day3.ipynb` uses it; the other notebooks
still use AgentCore Memory, and the and the later Runtime and Copilot builds are not present
to integrate with. See `docs/MEMORY_S3.md` for limitations and remaining work.

## Secure plan

The four security phases in `docs/PLAN_SECURE.md` are implemented: API-key
protection, hidden-instruction screening, the restricted agent OpenAPI
document, atomic sign-off payment, static dashboard hosting and Lambda
packaging support. Focused automated coverage also verifies screening,
CLM-1901 exclusion from evaluations, payment ordering, static route fallback,
Supabase URL configuration and no-second-payment resume behavior. Live AWS,
Supabase and real-model checks remain environment-dependent. Server-side
authentication uses `SUPABASE_URL`, falling back to
`NEXT_PUBLIC_SUPABASE_URL`; `VITE_SUPABASE_URL` is not required.

The pilot plan (`docs/PLAN.md`) is done: all six phases.

- `backend/`: FastAPI with PostgreSQL/Supabase from `DATABASE_URL`, seeded from `data/` at startup. Agent requests require `UNDERCOVER_API_KEY`; reads accept the key or a signed-in handler. A payout over $1,000 puts the claim in `waiting_for_sign_off`, and handler sign-off records payment atomically. `settings.py` picks local, development or production from `APP_ENV`; application startup fails if `DATABASE_URL` is absent`
- `backend` also has `run_agent` (`POST /api/claims/{id}/run`, runs the agent in the background) and `get_approval_limit`. `backend/demo_app.py` runs the same app with a scripted agent, for use without an API key (`npm run dev:demo`), and with `agent/demo.py`'s `demo_dispatch_runner`/`demo_resume_dispatch_runner` running a real bounded dispatch in-process with the stand-in model, so `/api/dispatches` works end to end without an agent service or a model key.
- `agent/`: the CLI queue coordinator (`agent/queue.py`) is plain Python orchestration with no model of its own; it gives each claim a fresh worker that runs through `run_durable`'s LangGraph (both `agent/queue.py` and `agent/worker.py` always use the durable path now), defaulting to `deepseek/deepseek-v4.1-flash` unless `MODEL_NAME` is set. The agent reads policy wording and the claims manual only through `search_knowledge`/`get_knowledge_section`, not a whole-document read, and each section read is recorded against the claim with `record_claim_source`. `run_durable` uses the hand-written LangGraph with checkpointed sign-off interrupts, rejection feedback and a separate payment node, and a single Langfuse trace spans a claim's first run, its sign-off interrupt and its resume. The service is `uv run -m agent --service` on port 8002. Instructions come from the backend. `uv run -m agent.worker` decides every waiting claim, or one claim given as an argument. The model-free dispatcher (`agent/dispatcher.py`) is available at the agent service `/dispatch` endpoint and accepts concurrency from 1 to 25 (default 3); it never makes claim decisions itself, picks its model from the current configuration version, and dispatches persist through the existing harness run records. Model usage and active claim timing are recorded in PostgreSQL/SQLite-compatible `model_usage` and `claim_timing` tables. `agent/standin.py` is a deterministic, no-LLM stand-in agent service (`/health`, `/run`, `/resume`) used only by the durable e2e suite, always approving the claimed amount and resubmitting its decision after a rejection rather than paying.
- `dashboard/`: Next.js (App Router, TypeScript), brand fonts and colors, light and dark mode. When Supabase browser variables are configured, `AuthGate` requires a session, `AuthPanel` signs handlers in with email and password, `lib/api.ts` sends the bearer token, and `UserMenu` signs out. The dedicated `/login` page shows the handler login or a clear configuration message; the client accepts `NEXT_PUBLIC_SUPABASE_*` and the lab-compatible `VITE_SUPABASE_*` names. Pages: the claims queue (`/`, status filter and counts, plus approved, declined and referred pie charts grouped by policy wording category; hover a slice for its exact percentage), a claim (`/claims/{id}`: story, items, documents, policy, history, decision, sign-off and payment, live agent activity that polls while the agent works, the policy wording and claims manual sections the agent explicitly read, a Run agent button on waiting claims, and Sign off and pay with a handler picker on claims waiting for sign-off), the read-only agent instructions (`/instructions`), the scoreboard (`/scoreboard`), configuration (`/configuration`), settings (`/settings`) and improvement rounds (`/improvement`: durable round status, history, start/stop controls and proposal approval or rejection). The current-run panel also shows a persisted run activity feed covering coordinator and claim-worker events. `lib/api.ts` is the typed API client
- The swarm evaluation slice now seeds held-out answer keys into dedicated
  tables, creates isolated evaluation claim copies with new IDs, excludes those
  copies from the queue and dispatch discovery, calculates persisted scoreboard
  measures, and exposes `/scoreboard` with evaluation detail and claim
  comparisons. Evaluation copies cannot be signed off or paid. A handler can
  stop a running evaluation from the scoreboard; `/evaluations/{id}/stop`
  requires a handler, is idempotent, and `execute_evaluation` polls the
  backend's live status between claims so a stop halts further launches
  within one poll interval. Both `agent/service.py`'s dispatch and evaluation
  background loops are recovered on startup: any queue run or evaluation
  left `running`/`planned` after an interruption is paused or stopped so a
  subsequent dispatch/evaluation start can resume cleanly.
- The dispatcher (`agent/dispatcher.py`) retries a transient model failure
  (rate limit or timeout) up to three times from the claim's own checkpoint
  with a short backoff, leaving the claim `in_progress` rather than failed if
  retries are exhausted; a non-transient failure gets one immediate retry in
  the same dispatch before falling back to the existing retry/failure
  bookkeeping and circuit breaker.
- The queue, held-out, harder and even-harder evaluation decision files include
  item-level reasons and approved amounts; existing evaluation scoring remains
  based on decision and payout.
- The Week 2 Day 5 lab reports item-level policy mismatch and missing-item
  metrics, using JSON-compatible numeric scores in improver evaluation results.
- When an LLM or inference provider fails, the claim is marked **Error** with a handler-appropriate failure reason (the full exception detail is logged to the process log and, when configured, Langfuse, not shown to handlers). The queue and claim page show that reason as a status tooltip, and the claim page has a Retry claim button that starts a fresh worker. Provider reasoning included in an agent message is logged as a separate activity event when available.
- Failed claims can be retried in bulk from the queue with a bounded concurrent dispatch. Individual retry still starts only the selected claim's durable graph, and failed claim detail pages show the persisted, handler-appropriate failure description.
- A persisted circuit breaker (`circuit_breakers` table, `GET /api/breakers`) tracks consecutive retryable failures of the backend and the model provider. After 3 it opens, the dispatcher pauses the run and logs a `circuit_open` activity, and the current-run panel explains the pause in plain language. After a 60-second cooldown a resume lets exactly one probe claim through; success closes the breaker and failure reopens it. Each run also records the `configuration_version` in force when it started.
- Queue runs can be paused, resumed from each claim's saved LangGraph checkpoint, or cancelled from the current-run panel. Pausing preserves unfinished claims and checkpoints; cancellation marks unfinished run items as cancelled without deleting claim state.
- Available automatic work (`GET /api/claims/available`) only ever lists claims that are `waiting`, so a claim already being worked cannot be picked up a second time. A run cannot be completed while it still has unprocessed (`to_do`) or in-progress claims, and `HarnessRepository`'s retry backoff and automatic-failure threshold take an injectable clock/config for deterministic tests.
- Active, decided and errored live claims can be reset individually from their detail page or globally from the queue with `POST /api/claims/{claim_id}/reset` and `POST /api/claims/reset` using `{"claim_ids": []}` for all eligible claims. Reset clears decisions, payments, events, harness records, usage, timing, recovery metadata and durable checkpoints, then returns claims to `waiting`; evaluation copies and already-waiting claims cannot be reset.
- `e2e/`: Playwright tests (`claims.spec.ts`) against the real dashboard and the demo-mode backend on ports 3100 and 8100 with an in-memory database: the queue and filter, running the agent, a payout over the limit blocked then signed off, the instructions page and light and dark mode. `dispatch.spec.ts` starts a real bounded dispatch from the dashboard against the in-process stand-in dispatcher and confirms claims within the sign-off limit are decided and the run completes. `scoreboard.spec.ts` covers the evaluation-start dialog plus (route-mocked) stopping a running evaluation and a completed evaluation's scoreboard row. Cypress component tests live next to the components (`*.cy.tsx`)
- `e2e-durable/`: a second Playwright suite (`durable.spec.ts`, `npm run e2e:durable`, `playwright.durable.config.ts`) against the dashboard (port 3101), a durable backend (`backend/demo_durable_app.py`, port 8101) and the stand-in agent service (port 8003): an approved sign-off dispatches without blocking the request and pays within five seconds, and a rejected sign-off sends the claim back to waiting for sign-off rather than paying it.
- `README.md` documents the project with setup and run instructions for Windows and Mac

Durable state implementation now includes:

- `backend/payout.py` and `POST /api/payout` own the payout calculation used by
  the agent, including the sign-off flag.
- The database uses the Postgres/Supabase URL, creates the `undercover` schema,
  persists attempt/thread and sign-off
  metadata, and keeps repeat payments and identical decisions idempotent.
  Payments are also stored in a unique-per-claim `payments` table, alongside
  the LangGraph checkpoint tables in the Postgres schema. `backend/database.py`
  and `agent/graph.py`'s `PostgresSaver` checkpointer share one bounded
  connection pool per process (`backend/pg_pool.py`, capped at 4 connections),
  instead of each opening its own raw connection.
- `agent/graph.py` provides the synchronous LangGraph claim graph with an
  interrupt for handler sign-off, rejection feedback, and a separate payment
  node. `agent --service` exposes the service on port 8002; `npm run dev`
  starts it beside the backend and dashboard.
- Langfuse tracing is optional and disabled when its keys are absent. The
  Playwright environment explicitly disables external database, tracing and
  agent-service access.
- The dashboard shows sign-off status and handler notes and can reject a
  proposed payout for re-review, and polls the claim after a sign-off action
  until it reaches a final state rather than assuming the immediate response
  is final.
- If dispatching a resume to the agent service fails after a handler signs off
  or rejects a payout, the claim is marked `error` with a durable, retryable
  event instead of the sign-off being silently lost; it shows up like any
  other failed claim and can be retried from the queue or its detail page.
- An opt-in PostgreSQL integration test
  (`backend/tests/test_postgres_integration.py`) seeds, checkpoints and reads
  back through a real schema when `POSTGRES_INTEGRATION_TEST_URL` is set to a
  disposable PostgreSQL instance, and is skipped otherwise. It is gated on
  its own variable, never the application's `DATABASE_URL`, so it can never
  run against a developer's real configured database by accident.

How to run it (Node 26 is required, see `.nvmrc`; run `uv sync` and `npm install` first, and put `OPENROUTER_API_KEY` in `.env` for the real agent):

- Local/development/production: set `DATABASE_URL` to a PostgreSQL/Supabase database, then use `npm run dev`, `npm run dev:development` or `npm start`. The backend and LangGraph checkpoint saver share the `undercover` schema.
- Local with the scripted agent and no API key: `npm run dev:demo` uses an isolated in-memory SQLite fixture for the demo only.
- Agent on the command line: `uv run -m agent.worker CLM-1001`, or `uv run -m agent.worker` for every waiting claim
- Everything checked: `npm run check` (includes `npm run e2e:durable`)

Implementation notes: the payout is capped by the amount claimed, not by per-category plan limits (the agent works the plan limits out from the wording). PostgreSQL is the application runtime database; the `undercover` schema contains the application tables and LangGraph checkpoint tables. A claim's attempt and thread are persisted before execution, graph checkpoints use `durability="sync"`, and the worker resumes saved `waiting`/`in_progress` threads after a restart. Durable sign-off keeps the claim in progress while the saved approval is dispatched to the agent; the legacy direct payment route remains compatible for local tests. Starting a claim that is already in progress is allowed, so a stuck claim can be run again. A missing `DATABASE_URL` fails application startup rather than creating a local database file.

Improvement state implementation now includes:

- `backend/configuration.py` seeds `MODEL_NAME` (when set to a free model) as
  the sole allowed model at default reasoning and zero price, instead of the
  lab's fixed allowed-model list.
- A handler can create an already-approved configuration or recipe version
  directly (`POST /api/configuration/versions`, `POST /api/recipes/versions`),
  not only through improver-proposed-and-approved changes; a disallowed model
  is still refused.
- `agent/improver.py`'s `read_results` tool returns the latest evaluation's
  misses, its five weakest correct explanations, and prior finished rounds'
  evidence (not just the current round), so the improver can read richer
  context than its own round. The improver's recipe-driven, free-form tool
  choice (including `conclude_round`) is unchanged by design: the recipe
  itself (`data/improver_recipe.md`) is a versioned, swappable, improvable
  artifact, not a fixed sequence to hard-code.
- `backend/improvement.py` snapshots the full recipe content (not just its
  version number) at round start, and the round's budget stop condition
  compares total round spend — evaluations, judge calls and improver cost
  together — against the configured budget, not improver cost alone.
- The improver and its evaluation runs carry round-scoped Langfuse trace/
  session metadata, so a round's work is traceable end to end.
- `dashboard/components/ImprovementView.tsx` shows a staged progress stepper
  for the current round (initial evaluations → change approval → final
  evaluations → recipe approval → verdict, or "stopped"), a before/after
  model-settings diff on a pending configuration proposal, and an expandable
  configuration/recipe diff per round in history
  (`ImprovementRoundHistory.tsx`).
- `e2e/improvement.spec.ts` covers a senior handler approving a configuration
  proposal (and the decision surviving a reload — the same fallback path
  used after a real restart), a senior handler rejecting a proposal with a
  reason, and concluding a round with no evaluations rolling back the
  version. The agent-service proposal routes remain unauthenticated by
  design, matching `docs/PLAN_IMPROVE.md`; a junior handler being denied
  these actions is covered at the Vitest component level rather than
  Playwright, since the e2e harness has no Auth stand-in yet to distinguish
  handler roles (deferred to a later build).

Brand notes: the brand file names Sea Green and Coral without hex values, so the dashboard uses `#2E9E83` and `#F4845F`.
