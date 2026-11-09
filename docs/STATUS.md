# Status

Phases 1 to 5 of the pilot plan (`docs/PLAN.md`) are done.

- `backend/`: FastAPI and SQLite, seeded from `data/` at startup. Read operations: `list_claims`, `get_claim`, `get_policy`, `get_claim_history`, `get_policy_wording`, `get_instructions`, `list_handlers`, `health`. Actions: `start_claim`, `record_decision`, `record_event`, `sign_off_claim`, `pay_claim`. A payout over $1,000 puts the claim in `waiting_for_sign_off`, and `pay_claim` returns 409 until a handler signs off. `settings.py` picks local, development or production from `APP_ENV`
- `backend` also has `run_agent` (`POST /api/claims/{id}/run`, runs the agent in the background) and `get_approval_limit`. `backend/demo_app.py` runs the same app with a scripted agent, for use without an API key (`npm run dev:demo`)
- `agent/`: `run(claim_id, thread_id)` uses the tools in `tools.py` (read claim, policy, history, wording; `calculate`; `submit_decision`; `pay_claim`) and the middleware in `middleware.py` (step logging, tool retry, backend refusals as text, a payout guardrail, a model call limit). Instructions come from the backend. A claim the model leaves undecided is referred. `uv run -m agent.worker` decides every waiting claim, or one claim given as an argument. `MODEL_NAME` picks the model
- `dashboard/`: Next.js (App Router, TypeScript), brand fonts and colors, light and dark mode. Pages: the claims queue (`/`, status filter and counts), a claim (`/claims/{id}`: story, items, documents, policy, history, decision, sign-off and payment, live agent activity that polls while the agent works, a Run agent button on waiting claims, and Sign off and pay with a handler picker on claims waiting for sign-off) and the read-only agent instructions (`/instructions`). `lib/api.ts` is the typed API client
- `e2e/`: one Playwright test of that page; Cypress component tests live next to the components (`*.cy.tsx`)

Run it: `uv sync`, `npm install`, then `npm run dev` (backend on 8000, dashboard on 3000). Node 26 is required (`.nvmrc`).

Brand notes: the brand file names Sea Green and Coral without hex values, so the dashboard uses `#2E9E83` and `#F4845F`.
