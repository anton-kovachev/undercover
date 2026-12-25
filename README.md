# AI FDE: The Forward Deployed Engineer & Agentic AI Architect

## UnderCover Agent: the Travel Insurance Platform

![An alien in disguise joins a line of travelers](assets/undercover.jpg)

Welcome to the most substantive commercial project I've ever made on any course! We will work on this project throughout the 3-week journey, culminating in a capstone that is truly enterprise grade.

This is the repo that accompanies the course. UnderCover is a fictional travel insurer. Over the three weeks we build its claims platform and an AI agent that handles claims, and in Week 3 we deploy it all to AWS.

_If you're looking at this in VS Code or Cursor, right-click `README.md` in the Explorer on the left and choose **Open Preview** to see it formatted._

## Key links

- My curriculum of courses on Udemy: [edwarddonner.com/curriculum](https://edwarddonner.com/curriculum)
- The course [resources](https://edwarddonner.com/2026/10/14/ai-fde-the-forward-deployed-engineer-agentic-ai-architect/)
- My digital avatar, which answers common questions about my courses: [edwarddonner.com/avatar](https://edwarddonner.com/avatar)

And in case you haven't heard it from me enough, I'd be delighted if you'd consider connecting or following on [LinkedIn](https://www.linkedin.com/in/eddonner/) or subscribing on [YouTube](https://youtube.com/@edward.donner).

## A note on API costs

While about $10 of API spend would be typical for this course, there are free alternatives for everything. Most labs have a free version whose name ends in `free`, the installation steps include a free coding agent, and in Week 3 the free route uses Render in place of AWS.

## For immediate help

Just ask your coding agent (Cursor, Claude Code, etc.). I've equipped it with full knowledge of the course, the labs and this project, and it can help!

## Sharing your work

I'd love to see what you build! Please share it with a pull request to `community_contributions`. The steps for that, and for pulling the latest code, are in [guides/for_agents/AGENT_GIT_GUIDE.md](guides/for_agents/AGENT_GIT_GUIDE.md), and your coding agent can take you through them.

## The UnderCover pilot: project documentation

This section documents the product as built so far: a backend, a dashboard for claims handlers and the UnderCover Agent, which decides claims. The requirements are in `docs/SPEC.md`, the pilot plan is `docs/PLAN.md`, the durable-state plan is `docs/PLAN_DURABLE.md`, and what exists right now is in `docs/STATUS.md`.

### What it does

UnderCover's handlers used to work a queue of claims by hand. Now:

1. Claims sit in a queue with the status **Waiting**.
2. A handler clicks **Run agent** on a claim (or you run the worker over the whole queue). The agent reads the claim, the policy, the customer's claim history and the policy wording, then records a decision: **approve** (with a payout), **decline** or **refer** (to a person), with a reason and the policy section it relied on.
3. Every step the agent takes is logged and shown live on the claim page.
4. **The payout rule:** a payout over **$1,000** is never paid automatically. The claim moves to **Waiting for sign-off**, and a handler who is allowed to approve over the limit signs it off in the dashboard. Sign-off records the payment atomically; the durable graph can resume its remaining work, while a rejection note sends the decision back for review. Payouts of $1,000 or less are paid by the agent straight away. The backend remains the final enforcement boundary.

Claim statuses: `waiting`, `in_progress`, `waiting_for_sign_off`, `sent_back`, `decided`, `error`.

### Folder layout

| Folder       | What is in it                                                                                                                        |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| `backend/`   | FastAPI app, PostgreSQL/Supabase database, payout and workflow rules, routes, the agent's instructions and backend tests             |
| `agent/`     | The UnderCover Agent: backend-coordinated CLI queue, durable LangGraph, AgentCore app, tools, tracing, demo model and tests           |
| `dashboard/` | Next.js (App Router, TypeScript) dashboard, with Vitest and Cypress component tests                                                  |
| `e2e/`       | Playwright end-to-end tests                                                                                                          |
| `data/`      | UnderCover's business data (claims, policies, customers, handlers, policy wording), loaded into the database when the backend starts |
| `docs/`      | The spec, tech stack, code standards, process, brand, status and plan                                                                |
| `scripts/`   | Small helper scripts used by `npm` commands                                                                                          |

### Architecture

```mermaid
flowchart LR
    Handler([Handler]) --> Dashboard["Dashboard<br/>Next.js :3000"]
    Dashboard -- "/api/* (proxied, BACKEND_URL)" --> Backend["Backend<br/>FastAPI :8000"]
    Backend -- "read/write" --> DB[("PostgreSQL / Supabase<br/>records + LangGraph checkpoints")]
    Backend -- "owned work<br/>(UNDERCOVER_AGENT / Runtime)" --> Agent["AgentCore app<br/>LangGraph :8080"]
    Agent -- "events, decisions, payments<br/>(API key + claim capability)" --> Backend
    Agent -- "fenced checkpoints" --> DB
    Agent -- "model calls" --> LLM["OpenRouter LLMs"]
    Agent -- "context lookups, MCP<br/>direct (local)" --> Context["Context layer<br/>MCP server :8006"]
    Agent -. "context + payment tools<br/>(UNDERCOVER_GATEWAY_URL, SigV4)" .-> Gateway["AgentCore Gateway<br/>+ Policy"]
    Gateway -.-> Context
    Gateway -.-> Backend
    Agent -. "optional: save / search<br/>(UNDERCOVER_MEMORY_*)" .-> Memory["Customer memory<br/>S3 + S3 Vectors + SageMaker"]
    Context -- "governed files<br/>context/" --> Files[("Policy wording, plans,<br/>claims manual")]
```

Solid arrows are the local setup (`npm run dev`). Dashed arrows are optional and only used when their environment variables are set: the Gateway route on AWS, and customer memory.

| Service | Role | Calls | Called by |
|---|---|---|---|
| Dashboard | Handler UI | Backend, through the Next.js proxy | Handlers |
| Backend | System of record and rules: claims, decisions, payouts, auth, queue and evaluations | Database, Agent | Dashboard, Agent, Gateway |
| Agent | LangGraph claim work and the improver | Backend, LLMs, Context layer or Gateway, memory | Backend |
| Context layer | Read-only MCP server for the business's documents, plans and rules | Its governed `context/` files | Agent, or the Gateway |
| Gateway | Policy-checked tool access on AWS (optional) | Context layer, Backend | Agent |
| Customer memory | Per-customer notes (optional) | S3, S3 Vectors, SageMaker | Agent |

- The dashboard calls `/api/...` and Next.js forwards those calls to the backend (`BACKEND_URL`).
- The backend owns claim data and rules. The agent uses its HTTP API and reads business documents through the context layer; the agent's durable checkpointer also connects to PostgreSQL.
- Clicking **Run agent** calls `POST /api/claims/{id}/run`; the backend issues a claim capability and dispatches the agent. Dispatches, evaluations and improvement rounds use backend-issued work leases. Protected claim writes also require the current claim capability; stale ownership is rejected.
- Locally the backend invokes the AgentCore app at `POST /invocations` using `Authorization: Bearer <UNDERCOVER_API_KEY>`. With `UNDERCOVER_AGENT_RUNTIME` set, it invokes that Runtime ARN instead. Do not retry an uncertain delivery before checking the work status.
- The database is PostgreSQL/Supabase from `DATABASE_URL`, and is seeded idempotently from `data/`. The `undercover` schema contains both application records and LangGraph checkpoints. SQLite is limited to offline tests and demo mode.

### The backend API

Every route is under `/api`. Interactive docs are at <http://localhost:8000/docs> while the backend runs.

| Method and path                     | What it does                                                                    |
| ----------------------------------- | ------------------------------------------------------------------------------- |
| `GET /health`                       | Is the backend up                                                               |
| `GET /claims`                       | The queue, with status, decision and payout                                     |
| `GET /claims/{id}`                  | One claim in full, with its events                                              |
| `GET /policies/{id}`                | A policy with its plan and add-ons                                              |
| `GET /customers/{id}/claim-history` | A customer's earlier claims                                                     |
| `GET /policy-wording`               | The policy wording (text)                                                       |
| `GET /instructions`                 | The agent's instructions (text, read only)                                      |
| `GET /handlers`                     | The claims handlers                                                             |
| `GET /approval-limit`               | The payout above which a sign-off is needed ($1,000)                            |
| `POST /claims/{id}/run`             | Start the agent on a waiting claim (409 if it is not waiting)                   |
| `POST /claims/{id}/start`           | Start a claim under a backend-issued work lease and return its claim capability |
| `POST /claims/{id}/start-direct`    | Start a direct claim worker and return its claim capability                     |
| `POST /claims/{id}/decision`        | Record approve, decline or refer, with payout, reason and policy section        |
| `POST /claims/{id}/events`          | Log one agent step                                                              |
| `POST /claims/{id}/sign-off`        | A handler signs off a payout over the limit                                     |
| `POST /claims/{id}/payment`         | Pay with the amount and current `claim_lease_token`                            |
| `POST /payout`                      | Calculate the payout and whether it needs sign-off                              |
| `POST /claims/{id}/reject-sign-off` | Save a handler rejection note and resume review                                 |
| `POST /dispatches/capped`           | Handler-authorized sequential batch, with required `claim_cap`                  |
| `POST /dispatches/snapshot-batch`   | Handler-authorized batch restricted to supplied initial claim IDs              |

Money is validated strictly: finite, between 0 and 1,000,000, at most two decimals. An approved payout can never exceed the amount claimed.
Protected claim decisions, events, payout calculations and payments require a
current `claim_lease_token` as well as the agent API key. Handler sign-off is a
separate authorized action.

### The agent

- **Tools** (`agent/tools.py`): claim read tools, the backend payout calculation, `submit_decision`, the legacy `pay_claim` and seven read-only context tools (`lookup_term`, `describe_fields`, `get_plan`, `get_claim_rules`, `search_reference_data`, `search_documents`, `read_section`). The durable graph does not expose direct payment to the model.
- **Context layer** (`context/`, port 8006, `npm run dev:context`): an MCP server over the governed files (glossary, data dictionary, plans, claim rules, reference data, policy wording, claims manual). Every answer starts with a `Source:` line naming file, system, owner and review date, and each lookup is recorded on the claim. It also runs on Lambda (`context.server.handler`). The backend seeds plans, rules and both documents from `context/` into its own tables and no longer serves `/api/knowledge/*`.
- **Decision record**: an approval must match a payout calculated for the claim's current attempt (`POST /api/payout` now takes `claim_id`), and every decision needs a reason, policy section and `decided_by`; otherwise the backend returns a 422 citing claims manual section 14. The claim stores the calculation, maker and manual version.
- **Customer memory** (`agent/memory.py`): optional S3 objects plus an S3 Vectors index, embedded by a SageMaker endpoint (all-MiniLM-L6-v2, 384 dimensions). It is off unless `UNDERCOVER_MEMORY_BUCKET`, `UNDERCOVER_MEMORY_VECTOR_BUCKET`, `UNDERCOVER_MEMORY_INDEX`, `UNDERCOVER_MEMORY_ENDPOINT` and `UNDERCOVER_MEMORY_DIMENSION` are all set; a partial set is a configuration error. When on, the backend queues a `memory_tasks` row in the decision transaction (not for referrals, security-check referrals or evaluation copies), and the graph's last `remember` node saves it after the claim is decided or paid. A failed save logs a `memory_warning`, leaves the decision and payment untouched and stays pending; retry with `uv run -m agent.reconcile`. `search_memory(query)` exists only when memory is on and the run is not an evaluation; it is bound to the claim's customer in code, excludes the current claim and reports errors as refusals. Not yet exercised against live AWS.
- **Dashboard**: the claim page lists the context each lookup used (file, system, owner, review date), and the decision panel shows who decided, the claims manual version and the payout calculation. A claim held by a Gateway refusal says so until a handler signs off. `npm run seed` reloads the database from `data/` and `context/`.
- **Gateway** (`agent/context.py`): with `UNDERCOVER_GATEWAY_URL` set, context lookups and payment go through the AgentCore Gateway with SigV4. The `pay_claim` target takes `claim_id`, `amount` and the current `claim_lease_token`; Gateway policy does not replace backend capability checks. A policy refusal is logged as a `gateway_refusal` event and the payment is held for sign-off (`POST /api/claims/{id}/gateway-hold`). Without the Gateway, context lookups use the context server directly (`UNDERCOVER_CONTEXT`, default `http://127.0.0.1:8006/mcp`). Live Gateway behavior has not been verified.
- **Middleware** (`agent/middleware.py`): step logging, retry of tool calls on network errors, backend refusals returned to the model as text, the payout guardrail, and a limit on model calls per run.
- **Durable graph** (`agent/graph.py`): synchronous PostgreSQL checkpoints with claim-capability validation in the checkpoint transaction, an approval interrupt, rejection feedback, a separate idempotent payment node and a 30-call limit. The in-memory test checkpointer does not fence stale workers.
- **Tracing** (`agent/tracing.py`): optional Langfuse tracing for a claim thread, including resumed work.
- **Instructions**: `backend/instructions.md`, served at `/api/instructions` and shown read only in the dashboard. The agent loads them from the backend at the start of every run.
- **If the model ends without deciding**, the claim is referred to a person with the reason "The agent could not reach a decision."
- **Models**: claim runs dispatched through the agent service, including the CLI queue, use the current configuration version's model (`openai/gpt-6-luna` and low reasoning effort by default, changeable through `/configuration` and the improver). Direct CLI claim runs and the improver's own calls use `agent/main.py`'s `DEFAULT_MODEL`, `deepseek/deepseek-v4.1-flash` at low reasoning effort. Either path, setting `MODEL_NAME` overrides the model entirely, for example `MODEL_NAME=openrouter/free`. Set `AGENT_RUNTIME=ollama` to use Ollama's `ollama.chat` runtime instead; it uses `gemma3:1b` by default, or the model named in `OLLAMA_MODEL`. Both runtimes use the same instructions, tools and payout safeguards.
- **Demo mode**: `agent/demo.py` is a scripted model that calculates each claim as one expense, approves it for the calculated payout and then tries to pay. It needs no API key and is what the end-to-end tests use.

### The dashboard

- **Claims queue** (`/`): all claims, with counts per status and a status filter.
- **Claim** (`/claims/CLM-1001`): the story, items, documents, policy, claim history, decision, sign-off and payment state, and live agent activity that refreshes while the agent works. Waiting claims have **Run agent**. Claims waiting for sign-off have a handler picker and **Sign off and pay**.
- **Agent instructions** (`/instructions`): the instructions, read only.
- Light and dark mode follow your system setting. Money is shown as `$1,250.00`.

### Configuration and environments

| Variable                                      | Meaning                                                     | Default                                     |
| --------------------------------------------- | ----------------------------------------------------------- | ------------------------------------------- |
| `APP_ENV`                                     | `local`, `development` or `production`                      | `local`                                     |
| `DATABASE_PATH`                               | Test-only SQLite path                                       | none                                        |
| `BACKEND_URL`                                 | Where the dashboard and the agent find the backend          | `http://127.0.0.1:8000`                     |
| `DATABASE_URL`                                | Required Supabase/Postgres session-pooler connection string | none; startup fails                         |
| `UNDERCOVER_AGENT`                            | Local AgentCore app base URL                                | `http://127.0.0.1:8080`                     |
| `UNDERCOVER_AGENT_RUNTIME`                    | AgentCore Runtime ARN, instead of local HTTP                | none                                        |
| `UNDERCOVER_API_KEY`                          | Agent API key; also the local invocation bearer             | required                                    |
| `UNDERCOVER_HANDLER_ACCESS_TOKEN`             | Signed-in handler token for CLI queue actions when auth is enabled | none                                  |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | Optional Langfuse tracing credentials                       | none                                        |
| `LOG_LEVEL`                                   | Backend log level                                           | `DEBUG`, `INFO` or `WARNING` by environment |
| `OPENROUTER_API_KEY`                          | Your OpenRouter key, needed to run the real agent           | none                                        |
| `MODEL_TIMEOUT_SECONDS`                       | Maximum wait for one model request                          | `120`                                       |
| `MODEL_NAME`                                  | Overrides the agent's model everywhere                      | none; configuration version/`deepseek/deepseek-v4.1-flash` |
| `AGENT_RUNTIME`                               | Agent runtime: `langchain` or `ollama`                      | `langchain`                                 |
| `OLLAMA_MODEL`                                | Ollama model when `AGENT_RUNTIME=ollama`                    | `gemma3:1b`                                 |

Secrets and keys go in `.env` in the repo root (it is not in git). Each environment should use its own PostgreSQL database or schema.

AWS Gateway and memory clients default to `eu-north-1`. Set `AWS_REGION` in `.env` to override it, and use the same region for the Gateway, memory resources, notebooks and AWS CLI. Changing the region does not move existing resources; check and tear down resources in their original region to avoid ongoing charges.

**Coordinated rollout:** Quiesce existing workers and memory readers and resolve
uncertain work delivery before changing versions. Coordinate the backend schema
and API, Gateway payment target schema (including `claim_lease_token`), and
agent/Runtime rollout; do not mix old workers or readers with the new contract.
Memory publication fencing and legacy memory compatibility are still being
integrated, including the lab adapters. Some legacy entries may be withheld
until verified migration, re-screening or republication. Assess and verify the
necessary work before re-enabling readers. Live Gateway, S3 and S3 Vectors
behavior has not been validated; no live AWS validation is claimed.

**Review checkpoint:** A persisted lock refuses sign-off and send-back until
the graph interrupt has been saved. A stopped worker can be restarted on its
saved thread after its ownership is released or expires. Before rollout,
verify pre-existing awaiting-review threads separately; they predate the lock.
The Runtime remains undeployed and not release-ready.

### Setup

The application runtime requires `DATABASE_URL` for PostgreSQL or Supabase.
The backend and LangGraph checkpointer share the `undercover` schema, which is
created idempotently at startup. SQLite is used only by the offline test
fixtures and `npm run dev:demo`.

You need: **git**, **uv** (installs Python 3.12 or later for you), **Node.js 26** (see `.nvmrc`) and, for the real agent, an **OpenRouter API key** (openrouter.ai). The agent can also run without a key in demo mode.

**1. Install the prerequisites (once)**

- uv, Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- uv, Mac or Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- Node 26, Mac or Linux: install [nvm](https://github.com/nvm-sh/nvm), then `nvm install 26 && nvm use 26`. Windows: install [nvm-windows](https://github.com/coreybutler/nvm-windows) and run `nvm install 26` then `nvm use 26`, or use the installer from nodejs.org. Check with `node --version`; it must print `v26.x`, because the project refuses older Node versions.

**2. Install the project's packages** (in a terminal in the repo folder)

```text
uv sync
npm install
```

`npm install` also installs the git hooks and the Playwright browser used by the end-to-end tests.

**3. Add your key**

Create a file called `.env` in the repo root containing:

```text
OPENROUTER_API_KEY=sk-or-your-key-here
DATABASE_URL=postgresql://user:password@host:5432/postgres
UNDERCOVER_API_KEY=replace-with-a-random-secret
```

Use the same random `UNDERCOVER_API_KEY` for the backend and local agent; keep it
private. On Mac or Linux: `echo "OPENROUTER_API_KEY=sk-or-your-key-here" > .env`. On Windows PowerShell: `Set-Content .env "OPENROUTER_API_KEY=sk-or-your-key-here"`. Add the database URL and agent key to that file too. To use a different or free OpenRouter model, add a line such as `MODEL_NAME=openrouter/free`.

To run locally through Ollama instead, install and start Ollama, then run `ollama pull gemma3:1b` and add this to `.env`:

```text
AGENT_RUNTIME=ollama
OLLAMA_MODEL=gemma3:1b
```

The Ollama runtime does not need `OPENROUTER_API_KEY`.

### Run it

**Start the backend, dashboard and agent service**

```text
npm run dev
```

- Dashboard: <http://localhost:3000>
- Backend: <http://localhost:8000> (API docs at <http://localhost:8000/docs>)
- AgentCore app: <http://localhost:8080/ping>

The first start creates the `undercover` schema and seeds PostgreSQL from
`data/`. Stop with Ctrl+C. Reseeding is idempotent; reset development data
with an explicit database administration operation.

**Run the agent on a claim**

- From the dashboard: open a waiting claim and click **Run agent**.
- From the command line, with the backend running:

```text
uv run --env-file .env -m agent.worker CLM-1001
```

**Run the agent on the queue**

```text
uv run --env-file .env -m agent.worker
```

This snapshots the eligible queue once and works claims that remain eligible in
backend-owned batches of up to 25. To limit the total, use
`uv run --env-file .env -m agent.worker --cap 5` or another positive cap. Caps
above 25 use successive batches. With handler authentication enabled, set
`UNDERCOVER_HANDLER_ACCESS_TOKEN` to a signed-in handler's access token. The
command waits for each batch and reports its backend summary; if a batch pauses
or stops, no later batch starts. Failed or stopped work gives a nonzero exit code.

**Run without an API key (demo mode)**

```text
npm run dev:demo
```

This runs the same app, but **Run agent** uses the scripted demo model. Claims of $1,000 or less are approved and paid, and larger ones stop at **Waiting for sign-off**, so you can try the whole flow for free.

**Other environments**

- Development: `npm run dev:development` (uses the PostgreSQL database in `DATABASE_URL`).
- Production: `npm start` builds the dashboard and starts all three services with `APP_ENV=production`.

**Debug in VS Code**

Select the project's `.venv` Python interpreter, then choose **UnderCover: Backend**, **UnderCover: Agent** or **UnderCover: Backend + Agent** from Run and Debug. The launch configurations load `.env`; the backend and agent require `DATABASE_URL` and `UNDERCOVER_API_KEY`, and real model runs also need the configured model credentials.

### Tests and checks

| Command                   | What it runs                                                                                                                              |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `npm run check`           | Everything below, in order. Must pass before work is done                                                                                 |
| `npm run check:python`    | `ruff` format and lint, `pyright` and `pytest` (with an 80% coverage minimum)                                                             |
| `npm run check:ts`        | `prettier`, `eslint`, `tsc` and Vitest (with an 80% coverage minimum)                                                                     |
| `npm run test:components` | Cypress component tests                                                                                                                   |
| `npm run e2e`             | Playwright tests against the real backend and dashboard with the demo agent, on their own ports (8100 and 3100) and an in-memory database |
| `uv run pytest -q`        | Just the Python tests                                                                                                                     |
| `npm run format`          | Format the code                                                                                                                           |

No test ever calls a model. The git pre-commit hook runs the relevant checks on each commit.

### Troubleshooting

- **`npm install` fails with an engine error:** your Node is older than 26. Run `nvm use 26` (or `nvm install 26`) and check `node --version`.
- **The dashboard shows "Could not load the claims" or "Backend: down":** the backend is not running or is on another port. Use `npm run dev`, which starts both.
- **`KeyError: 'OPENROUTER_API_KEY'` when running the agent:** the key is missing. Add it to `.env`, or use `npm run dev:demo`.
- **Ollama agent cannot connect:** start the Ollama service and pull the configured model, for example `ollama pull gemma3:1b`. Check that `.env` has `AGENT_RUNTIME=ollama`.
- **A claim stays "In progress":** check the claim activity and backend log. A current worker's claim capability prevents a second worker from taking over; recover only after the owner has stopped or its lease has expired.
- **Port 3000 or 8000 is already in use:** stop the other process, or stop the earlier `npm run dev`.
- **You want a clean slate:** stop the servers and use an explicit database administration operation against the configured PostgreSQL database.
- **`uv` or `npm` is not found after installing:** open a new terminal so the new PATH is picked up.

## The journey

Week 1 Day 1 is in the `setup/` folder and Week 1 Day 2 is in `labs/`. From Week 1 Day 3 onwards we work in the entire repo. The installation steps for each day are in [setup/INSTRUCTIONS.md](setup/INSTRUCTIONS.md), and the [guides](guides/) folder has guides to the command line, git, Python and other foundations if you'd like a refresher.

### Switching to my version

You can follow the whole course on `main` with your own build, without ever switching branches. On each day that we build the product with a coding agent, my version is on two branches:

- `week1day5-start` and so on: my build so far, with the day's product brief in `docs/`
- `week1day5-end` and so on: my build at the end of the day

Switch to one with `git checkout`, for example `git checkout week1day5-end`. If you carry on with your own build instead, copy the day's brief from `labs/` into `docs/` yourself, for example `labs/week1day5_product_HARNESS.md` to `docs/HARNESS.md`.

Commit your own changes before you switch branches. Your `.env` file isn't in git, so it stays as it is when you switch.

### Week 1: Become an AI Engineer

**Day 1: Path to FDE**

- The opening Colab: [Instant gratification](https://colab.research.google.com/drive/1tyDDXRnhdZll3dLpwuo_r3viQL4FzUwo?usp=sharing)
- [setup/setup.ipynb](setup/setup.ipynb): the same notebook on your own computer, with your key in a `.env` file
- [setup/INSTRUCTIONS.md](setup/INSTRUCTIONS.md): installing the tools and cloning this repo

**Day 2: Frontier LLMs & Agents**

- Lab: [labs/week1day2.ipynb](labs/week1day2.ipynb), or [labs/week1day2free.ipynb](labs/week1day2free.ipynb) on free models

**Day 3: Coding Agents & ADLC**

- Installing a coding agent: [setup/INSTRUCTIONS.md](setup/INSTRUCTIONS.md#week-1-day-3)
- Your coding agent builds the pilot on `main` from the documents in [docs/](docs/)
- My build: `git checkout week1day3-end`

**Day 4: Open-Source, Local, Token Cost**

- Lab: [labs/week1day4.ipynb](labs/week1day4.ipynb), or [labs/week1day4free.ipynb](labs/week1day4free.ipynb) on free models, or [labs/week1day4cpu.ipynb](labs/week1day4cpu.ipynb) for a computer without a GPU

**Day 5: Harness Engineering**

- To start from my build: `git checkout week1day5-start`
- Lab 1: [labs/week1day5_lab1.ipynb](labs/week1day5_lab1.ipynb), the Claude Agent SDK
- Lab 2: [labs/week1day5_lab2.ipynb](labs/week1day5_lab2.ipynb), Deep Agents, or [labs/week1day5_lab2free.ipynb](labs/week1day5_lab2free.ipynb) on free models
- Product brief: [labs/week1day5_product_HARNESS.md](labs/week1day5_product_HARNESS.md), copied to `docs/HARNESS.md`
- My build: `git checkout week1day5-end`

### Week 2: Become an AI Architect

**Day 1: Agent Architecture, Evals, Observability**

- Lab: [labs/week2day1.ipynb](labs/week2day1.ipynb), or [labs/week2day1free.ipynb](labs/week2day1free.ipynb) on free models

**Day 2: Agentic RAG, MCP, Memory**

- Lab: [labs/week2day2.ipynb](labs/week2day2.ipynb), or [labs/week2day2free.ipynb](labs/week2day2free.ipynb) on free models

**Day 3: Durable State & Human in the Loop**

- To start from my build: `git checkout week2day3-start`
- Lab: [labs/week2day3.ipynb](labs/week2day3.ipynb), or [labs/week2day3free.ipynb](labs/week2day3free.ipynb) on free models
- Product brief: [labs/week2day3_product_DURABLE.md](labs/week2day3_product_DURABLE.md), copied to `docs/DURABLE.md`
- My build: `git checkout week2day3-end`, then `npm run seed` before your first `npm run dev`

**Day 4: Agent Swarms**

- To start from my build: `git checkout week2day4-start`
- Lab: [labs/week2day4.ipynb](labs/week2day4.ipynb), or [labs/week2day4free.ipynb](labs/week2day4free.ipynb) on free models
- Product brief: [labs/week2day4_product_SWARM.md](labs/week2day4_product_SWARM.md), copied to `docs/SWARM.md`
- My build: `git checkout week2day4-end`

**Day 5: Self-Improvement, RSI**

- To start from my build: `git checkout week2day5-start`
- Lab: [labs/week2day5.ipynb](labs/week2day5.ipynb), or [labs/week2day5free.ipynb](labs/week2day5free.ipynb) on free models
- Product brief: [labs/week2day5_product_IMPROVE.md](labs/week2day5_product_IMPROVE.md), copied to `docs/IMPROVE.md`
- My build: `git checkout week2day5-end`

### Week 3: Become an AI FDE

This week UnderCover goes into production on AWS, and the free route uses Render. To see what you're spending on AWS, run `uv run monitor.py`.

**Day 1: AI Solutions Architect**

- Lab: [labs/week3day1.ipynb](labs/week3day1.ipynb), setting up AWS, or [labs/week3day1free.ipynb](labs/week3day1free.ipynb), setting up Render

**Day 2: Security, Guardrails, API Gateways**

- To start from my build: `git checkout week3day2-start`
- Lab 1: [labs/week3day2_lab1.ipynb](labs/week3day2_lab1.ipynb), or [labs/week3day2_lab1free.ipynb](labs/week3day2_lab1free.ipynb) on free models
- Product brief: [labs/week3day2_product_SECURE.md](labs/week3day2_product_SECURE.md), copied to `docs/SECURE.md`
- My build: `git checkout week3day2-end`, then add `UNDERCOVER_API_KEY` to your `.env` with a random value from `uv run python -c "import secrets; print(secrets.token_hex(32))"`
- Lab 2: [labs/week3day2_lab2.ipynb](labs/week3day2_lab2.ipynb) on AWS, or [labs/week3day2_lab2free.ipynb](labs/week3day2_lab2free.ipynb) on Render

**Day 3: Enterprise Context Layer & Integrations**

- To start from my build: `git checkout week3day3-start`
- Product brief: [labs/week3day3_product_CONTEXT.md](labs/week3day3_product_CONTEXT.md), copied to `docs/CONTEXT.md`
- My build: `git checkout week3day3-end`
- Lab: [labs/week3day3.ipynb](labs/week3day3.ipynb) on AWS, with the S3 + SageMaker memory set up by [labs/week3day3_memory.py](labs/week3day3_memory.py), or [labs/week3day3free.ipynb](labs/week3day3free.ipynb) on your own computer

**Day 4: Production Deployment**

- To start from my build: `git checkout week3day4-start`
- Lab 1: [labs/week3day4_lab1.ipynb](labs/week3day4_lab1.ipynb), AgentCore Runtime
- Product brief: [labs/week3day4_product_RUNTIME.md](labs/week3day4_product_RUNTIME.md), copied to `docs/RUNTIME.md`
- My build: `git checkout week3day4-end`
- Lab 2: [labs/week3day4_lab2.ipynb](labs/week3day4_lab2.ipynb) on AWS, or [labs/week3day4_lab2free.ipynb](labs/week3day4_lab2free.ipynb) on Render

**Day 5: Capstone**

- To start from my build: `git checkout week3day5-start`
- Product brief: [labs/week3day5_product_COPILOT.md](labs/week3day5_product_COPILOT.md), copied to `docs/COPILOT.md`
- My build: `git checkout week3day5-end`
- Lab 1: [labs/week3day5_lab1.ipynb](labs/week3day5_lab1.ipynb) on AWS, or [labs/week3day5_lab1free.ipynb](labs/week3day5_lab1free.ipynb) on Render
- Lab 2: [labs/week3day5_lab2.ipynb](labs/week3day5_lab2.ipynb), the final teardown

## The branches

| Command                        | What it gets you                                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| `git checkout main`            | The starting point: setup, labs, guides, data, and the product's documents and skeleton before the Week 1 Day 3 build                 |
| `git checkout week1day3-end`   | The pilot: a FastAPI backend, a dashboard for claims handlers and a first agent                                                       |
| `git checkout week1day5-start` | My build so far, with the brief in `docs/HARNESS.md`                                                                                  |
| `git checkout week1day5-end`   | The agent's harness: its tools, middleware and instructions, and the claims manual as documents it can search                         |
| `git checkout week2day3-start` | My build so far, with the brief in `docs/DURABLE.md`                                                                                  |
| `git checkout week2day3-end`   | Durable state: Supabase, the claim agent as a LangGraph graph that carries on after a restart, and the payout rules                   |
| `git checkout week2day4-start` | My build so far, with the brief in `docs/SWARM.md`                                                                                    |
| `git checkout week2day4-end`   | The swarm: a dispatcher, started from the dashboard, that works the claims with up to 25 claim agents in parallel                     |
| `git checkout week2day5-start` | My build so far, with the brief in `docs/IMPROVE.md`                                                                                  |
| `git checkout week2day5-end`   | Self-improvement: the agent's configuration in versions, an improver agent whose changes a handler approves, and sign-in for handlers |
| `git checkout week3day2-start` | My build so far, with the brief in `docs/SECURE.md`                                                                                   |
| `git checkout week3day2-end`   | Security: an API key for the agent, a check for instructions hidden in claims, and the app ready to run on Lambda                     |
| `git checkout week3day3-start` | My build so far, with the brief in `docs/CONTEXT.md`                                                                                  |
| `git checkout week3day3-end`   | The context layer as its own MCP server, a memory for the agent, and the agent's tools through the Gateway                            |
| `git checkout week3day4-start` | My build so far, with the brief in `docs/RUNTIME.md` and the `runtime/` and `agentcore/` folders for deploying the agent              |
| `git checkout week3day4-end`   | The agent as an AgentCore app, and Sign off or Send back for a claim waiting on a handler                                             |
| `git checkout week3day5-start` | My build so far, with the brief in `docs/COPILOT.md`                                                                                  |
| `git checkout week3day5-end`   | The finished product, with the UnderCover Copilot, a chat for handlers in the dashboard's sidebar                                     |
