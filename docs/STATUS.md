# Status

The pilot plan (`docs/PLAN.md`) is done: all six phases.

- `backend/`: FastAPI and SQLite, seeded from `data/` at startup. Read operations: `list_claims`, `get_claim`, `get_policy`, `get_claim_history`, `get_policy_wording`, `get_instructions`, `list_handlers`, `health`. Actions: `start_claim`, `record_decision`, `record_event`, `sign_off_claim`, `pay_claim`. A payout over $1,000 puts the claim in `waiting_for_sign_off`, and `pay_claim` returns 409 until a handler signs off. `settings.py` picks local, development or production from `APP_ENV`
- `backend` also has `run_agent` (`POST /api/claims/{id}/run`, runs the agent in the background) and `get_approval_limit`. `backend/demo_app.py` runs the same app with a scripted agent, for use without an API key (`npm run dev:demo`)
- `agent/`: `run(claim_id, thread_id)` uses the tools in `tools.py` (read claim, policy, history, wording; `calculate`; `submit_decision`; `pay_claim`) and the middleware in `middleware.py` (step logging, tool retry, backend refusals as text, a payout guardrail, a model call limit). Instructions come from the backend. A claim the model leaves undecided is referred. `uv run -m agent.worker` decides every waiting claim, or one claim given as an argument. `MODEL_NAME` picks the model
- `dashboard/`: Next.js (App Router, TypeScript), brand fonts and colors, light and dark mode. Pages: the claims queue (`/`, status filter and counts), a claim (`/claims/{id}`: story, items, documents, policy, history, decision, sign-off and payment, live agent activity that polls while the agent works, a Run agent button on waiting claims, and Sign off and pay with a handler picker on claims waiting for sign-off) and the read-only agent instructions (`/instructions`). `lib/api.ts` is the typed API client
- `e2e/`: Playwright tests (`claims.spec.ts`) against the real dashboard and the demo-mode backend on ports 3100 and 8100 with an in-memory database: the queue and filter, running the agent, a payout over the limit blocked then signed off, the instructions page and light and dark mode. Cypress component tests live next to the components (`*.cy.tsx`)
- `README.md` documents the project with setup and run instructions for Windows and Mac

How to run it (Node 26 is required, see `.nvmrc`; run `uv sync` and `npm install` first, and put `OPENROUTER_API_KEY` in `.env` for the real agent):

- Local: `npm run dev` (backend on 8000, dashboard on 3000, database `undercover.local.db`)
- Local with the scripted agent and no API key: `npm run dev:demo`
- Development: `npm run dev:development` (`APP_ENV=development`, database `undercover.development.db`)
- Production: `npm start` (builds the dashboard, then runs both servers with `APP_ENV=production`, database `undercover.db`)
- Agent on the command line: `uv run -m agent.worker CLM-1001`, or `uv run -m agent.worker` for every waiting claim
- Everything checked: `npm run check`

Deviations from the plan: a payout is capped by the amount claimed, not by per-category plan limits (the agent works the plan limits out from the wording); sign-off moves a claim to decided and payment is a separate call, so the dashboard does both with one button; starting a claim that is already in progress is allowed, so a stuck claim can be run again.

Brand notes: the brand file names Sea Green and Coral without hex values, so the dashboard uses `#2E9E83` and `#F4845F`.
