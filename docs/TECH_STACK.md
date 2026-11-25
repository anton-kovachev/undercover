# Tech stack

- `backend/`: FastAPI backed by PostgreSQL/Supabase through `DATABASE_URL`, using the `undercover` schema for application records and LangGraph checkpoints. SQLite is restricted to isolated offline tests and the demo fixture; it is not an application runtime backend. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Paying a claim is a separate idempotent operation that takes the amount.
- `agent/`: the queue coordinator remains on LangChain's `create_agent`; an individual claim uses a hand-written synchronous LangGraph graph with the PostgreSQL checkpointer in the `undercover` schema. A memory checkpointer is available only for offline tests. The standalone service runs on port 8002 and resumes saved claim threads after process restarts. It reaches claims and its instructions only through the backend's API. It uses the model in `MODEL_NAME`, or the configured default, and supports Langfuse tracing through `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`.
- `dashboard/`: NextJS with AppRouter and TypeScript.
- `e2e/`: Playwright e2e tests. Cypress component tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. The OpenRouter key is `OPENROUTER_API_KEY` in `.env`. The agent service address is `UNDERCOVER_AGENT`, defaulting to `http://127.0.0.1:8002`.
