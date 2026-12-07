# Tech stack

- `backend/`: FastAPI backed by PostgreSQL/Supabase through `DATABASE_URL`, using the `undercover` schema for application records and LangGraph checkpoints. SQLite is restricted to isolated offline tests and the demo fixture; it is not an application runtime backend. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Paying a claim is a separate idempotent operation that takes the amount.
- `agent/`: the queue coordinator remains on LangChain's `create_agent`; an individual claim uses a hand-written synchronous LangGraph graph with the PostgreSQL checkpointer in the `undercover` schema. A memory checkpointer is available only for offline tests. The standalone service runs on port 8002 and resumes saved claim threads after process restarts. It reaches claims and its instructions only through the backend's API. It uses the model in `MODEL_NAME`, or the configured default, and supports Langfuse tracing through `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`.
- `dashboard/`: NextJS with AppRouter and TypeScript.
- `e2e/`: Playwright e2e tests. Cypress component tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. The OpenRouter key is `OPENROUTER_API_KEY` in `.env`. The agent service address is `UNDERCOVER_AGENT`, defaulting to `http://127.0.0.1:8002`.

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
