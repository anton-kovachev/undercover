# Tech stack

- `backend/`: FastAPI backed by PostgreSQL/Supabase through `DATABASE_URL`, using the `undercover` schema for application records and LangGraph checkpoints. SQLite is restricted to isolated offline tests and the demo fixture; it is not an application runtime backend. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Agent payment is an idempotent operation requiring the amount and current `claim_lease_token`; handler sign-off records an over-limit payment atomically.
- `agent/`: claim decisions use a synchronous LangGraph graph with a PostgreSQL checkpointer in the `undercover` schema. Claim checkpoint writes validate the current claim capability in the same transaction. The memory checkpointer is for offline tests only and does not provide that fencing. The AgentCore-compatible app serves local invocations on port 8080. The backend owns dispatch, evaluation and improvement work leases; claim workers also receive claim-specific capabilities. Both are renewed while work runs, and the backend validates them with protected writes. Claims and instructions come through the backend's API. The model comes from `MODEL_NAME` or the configured default.
- `dashboard/`: NextJS with AppRouter and TypeScript.
- `e2e/`: Playwright e2e tests. Cypress component tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. The OpenRouter key is `OPENROUTER_API_KEY` in `.env`. The local agent address is `UNDERCOVER_AGENT`, defaulting to `http://127.0.0.1:8080`; `UNDERCOVER_AGENT_RUNTIME` selects an AgentCore Runtime ARN instead.

Locally the backend sends `POST /invocations` with a bearer
`UNDERCOVER_API_KEY`; Runtime invocation uses AWS authorization. The local
AgentCore app exposes `GET /ping`. The backend accepts its agent key on
agent APIs, while handler actions, including CLI batch starts, require a
signed-in handler when authentication is enabled. Gateway `pay_claim` also
requires the current `claim_lease_token`; its policy does not replace backend
ownership validation.

## Deployment

`npm run build` creates the static dashboard in `dashboard/dist`. The
FastAPI app serves that folder, including the SPA shell for client-side
routes, and returns JSON 404s for unknown `/api/` paths. `handler` in
`backend.main` is the Mangum AWS Lambda Function URL entry point.

`npm run package:lambda` exports the `server` dependency group, installs
Linux/Python 3.12 wheels, and creates `build/undercover-lambda.zip` containing
`backend/`, `data/` and `dashboard/dist/`. The Lambda environment needs
`DATABASE_URL` (Supabase transaction pooler on port 6543),
`SUPABASE_URL` (or the matching `NEXT_PUBLIC_SUPABASE_URL` public URL), and
`UNDERCOVER_API_KEY`. A plain web server runs
`uv run -m uvicorn backend.main:app --host 0.0.0.0 --port 8000`.

The Runtime package uses the locked `runtime` dependency group. Its scoped
role is synthesized from the configured Gateway, S3 object bucket, S3 Vectors
indexes and SageMaker embedding endpoint; it does not use AgentCore Memory.
`AWS_REGION` defaults to `eu-north-1`. The lab forwards non-secret settings
from `agentcore/.env.local` and supplies the three secrets through AgentCore
Identity. See `docs/STATUS.md` before deploying: Runtime integration and live
AWS access remain unverified. Runtime is undeployed and not release-ready.

A persisted claim review lock prevents a handler from reviewing a decision
until its graph interrupt is saved. The worker releases the lock through its
fenced recovery acknowledgement; if it stops first, restarting the claim
continues its saved thread. Existing awaiting-review claims predate this
protection and need their interrupts checked during a quiesced rollout.

The capability and Gateway payment contracts require a coordinated rollout:
quiesce existing workers and readers, then coordinate the backend schema and
API, Gateway target schema, and agent/Runtime versions before resuming work.
Do not mix old workers or readers with the new contracts. Memory publication
fencing and legacy memory compatibility remain under integration; plan and
verify any required migration before re-enabling memory readers. No live AWS
validation has been completed.
