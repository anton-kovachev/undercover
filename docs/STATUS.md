# Status

Phases 1 to 3 of the pilot plan (`docs/PLAN.md`) are done.

- `backend/`: FastAPI and SQLite, seeded from `data/` at startup. Read operations: `list_claims`, `get_claim`, `get_policy`, `get_claim_history`, `get_policy_wording`, `get_instructions`, `list_handlers`, `health`. Actions: `start_claim`, `record_decision`, `record_event`, `sign_off_claim`, `pay_claim`. A payout over $1,000 puts the claim in `waiting_for_sign_off`, and `pay_claim` returns 409 until a handler signs off. `settings.py` picks local, development or production from `APP_ENV`
- `agent/`: the entry point `run(claim_id, thread_id)`, with one tool that calls the health route
- `dashboard/`: Next.js (App Router, TypeScript) with the brand fonts and colors; one page that shows whether the backend is up
- `e2e/`: one Playwright test of that page; Cypress component tests live next to the components (`*.cy.tsx`)

Run it: `uv sync`, `npm install`, then `npm run dev` (backend on 8000, dashboard on 3000). Node 26 is required (`.nvmrc`).

Brand notes: the brand file names Sea Green and Coral without hex values, so the dashboard uses `#2E9E83` and `#F4845F`.
