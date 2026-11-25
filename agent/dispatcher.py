"""Model-free bounded dispatch of durable claim graphs."""

import operator
from collections.abc import Callable
from typing import Annotated, Any, TypedDict, cast

import httpx
from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from agent.api import BackendApi, BackendError, backend_client
from agent.graph import DispatchControlError, run_durable
from agent.main import current_model

MAX_CONCURRENCY = 25
DEFAULT_CONCURRENCY = 5


class DispatchState(TypedDict):
    """State carried by the model-free dispatcher."""

    run_id: str
    concurrency: int
    claims: list[dict[str, Any]]
    results: Annotated[list[dict[str, str]], operator.add]


BREAKER_CATEGORIES = ("backend", "model")


class BreakerOpenError(Exception):
    """Signal that a dependency's circuit breaker refuses new work."""


def failure_category(error: Exception) -> str:
    """Name the dependency a retryable failure points at."""
    if isinstance(error, httpx.HTTPError):
        return "backend"
    if isinstance(error, BackendError) and error.status_code >= 500:  # noqa: PLR2004
        return "backend"
    return "model"


def is_outage(error: Exception) -> bool:
    """Tell a dependency outage from a problem with the claim itself."""
    return not (
        isinstance(error, BackendError) and error.status_code < 500  # noqa: PLR2004
    )


def admit_work(api: BackendApi) -> None:
    """Refuse new work while any dependency's breaker is open."""
    for category in BREAKER_CATEGORIES:
        if not api.admit_breaker(category)["allowed"]:
            raise BreakerOpenError(category)


def note_success(api: BackendApi) -> None:
    """Close the breakers once a claim ran end to end."""
    for category in BREAKER_CATEGORIES:
        api.record_breaker_success(category)


def note_failure(api: BackendApi, run_id: str, claim_id: str, error: Exception) -> None:
    """Count an outage-type failure and pause the run when the breaker opens."""
    if not is_outage(error):
        return
    category = failure_category(error)
    reason = f"{type(error).__name__}: {error}"
    try:
        breaker = api.record_breaker_failure(category, reason)
        if breaker["state"] == "open":
            api.record_run_activity(
                run_id,
                claim_id,
                "circuit_open",
                f"The {category} circuit breaker opened after repeated "
                f"failures; new work is paused. Last error: {reason}",
            )
            api.pause_queue_run(run_id)
    except (httpx.HTTPError, BackendError):
        return


ClaimWorker = Callable[[BackendApi, str, str, BaseChatModel], str]


def durable_worker(
    api: BackendApi, claim_id: str, thread_id: str, llm: BaseChatModel
) -> str:
    """Run one claim graph using its own durable thread."""
    return run_durable(api, claim_id, thread_id, llm)


def build_dispatcher(  # noqa: C901, PLR0912, PLR0915
    api: BackendApi,
    llm_factory: Callable[[], BaseChatModel] = current_model,
    worker: ClaimWorker = durable_worker,
) -> Any:  # noqa: ANN401
    """Build a model-free dispatcher graph with bounded fan-out."""

    def list_work(state: DispatchState) -> dict[str, object]:
        """Read eligible claims from the backend."""
        run = api.get_queue_run(state["run_id"])
        if run.get("status", "running") != "running":
            return {"claims": []}
        planned = {
            str(todo["claim_id"])
            for todo in run["todos"]
            if todo.get("status") in {None, "waiting", "to_do", "in_progress"}
        }
        claims = [
            claim
            for claim in api.list_available_claims()
            if str(claim["claim_id"]) in planned
        ]
        return {"claims": claims}

    def fan_out(state: DispatchState) -> list[Send]:
        """Create one isolated worker invocation per claim."""
        return [
            Send(
                "worker",
                {
                    "run_id": state["run_id"],
                    "claim": claim,
                },
            )
            for claim in state["claims"]
        ]

    def process_claim(  # noqa: C901, PLR0912
        state: dict[str, object],
    ) -> dict[str, object]:
        """Start or resume one claim and persist its run outcome."""
        claim = state["claim"]
        if not isinstance(claim, dict):
            raise TypeError("Dispatcher worker received an invalid claim.")
        claim_id = str(claim["claim_id"])
        thread_id = str(claim.get("thread_id") or claim_id)
        run_id = str(state["run_id"])
        worker_api = api
        try:
            run = worker_api.get_queue_run(run_id)
            if run.get("status", "running") != "running":
                raise DispatchControlError(
                    "cancelled" if run["status"] == "cancelled" else "paused"
                )
            todo = next(
                todo for todo in run["todos"] if str(todo["claim_id"]) == claim_id
            )
            admit_work(worker_api)
            if claim.get("status") == "waiting":
                worker_api.start_claim(claim_id)
            if todo.get("status", "to_do") == "to_do":
                worker_api.start_run_claim(run_id, claim_id)
            llm = llm_factory()
            if worker is durable_worker:

                def control() -> None:
                    current = worker_api.get_queue_run(run_id)
                    if current["status"] in {"paused", "cancelled"}:
                        raise DispatchControlError(current["status"])

                reply = run_durable(
                    worker_api,
                    claim_id,
                    thread_id,
                    llm,
                    run_id=run_id,
                    control=control,
                )
            else:
                reply = worker(worker_api, claim_id, thread_id, llm)
            worker_api.complete_run_claim(run_id, claim_id, reply)
            note_success(worker_api)
            result = "completed"
        except DispatchControlError as control_error:
            result = control_error.status
        except BreakerOpenError:
            result = "deferred"
        except Exception as error:
            current = worker_api.get_queue_run(run_id)
            if current["status"] in {"paused", "cancelled"}:
                result = str(current["status"])
            else:
                reason = f"{type(error).__name__}: {error}"
                worker_api.retry_run_claim(run_id, claim_id, reason)
                note_failure(worker_api, run_id, claim_id, error)
                result = "failed"
        return {"results": [{"claim_id": claim_id, "status": result}]}

    builder = StateGraph(DispatchState)
    builder.add_node("list_work", cast(Any, list_work))
    builder.add_node("worker", cast(Any, process_claim))
    builder.add_edge(START, "list_work")
    builder.add_conditional_edges("list_work", fan_out, ["worker"])
    builder.add_edge("worker", END)
    return builder.compile()


def dispatch(
    concurrency: int = DEFAULT_CONCURRENCY,
    llm_factory: Callable[[], BaseChatModel] = current_model,
    worker: ClaimWorker = durable_worker,
    client: httpx.Client | None = None,
) -> dict[str, object]:
    """Run eligible claims with a bounded model-free dispatcher."""
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
    http = client or backend_client()
    try:
        api = BackendApi(http)
        available = api.list_available_claims()
        if not available:
            return {"status": "empty", "results": []}
        run = api.start_queue_run(min(len(available), MAX_CONCURRENCY))
        return run_dispatch(
            api,
            str(run["run_id"]),
            concurrency,
            llm_factory,
            worker,
        )
    finally:
        if client is None:
            http.close()


def run_dispatch(
    api: BackendApi,
    run_id: str,
    concurrency: int,
    llm_factory: Callable[[], BaseChatModel] = current_model,
    worker: ClaimWorker = durable_worker,
) -> dict[str, object]:
    """Execute one already-created dispatch run."""
    graph = build_dispatcher(api, llm_factory, worker)
    result = graph.invoke(
        {
            "run_id": run_id,
            "concurrency": concurrency,
            "claims": [],
            "results": [],
        },
        config={"max_concurrency": concurrency},
    )
    run = api.get_queue_run(run_id)
    deferred = any(item["status"] == "deferred" for item in result.get("results", []))
    if deferred and run["status"] == "running":
        api.pause_queue_run(run_id)
    elif run["status"] == "running":
        api.complete_queue_run(
            run_id,
            f"Dispatched {len(result.get('results', []))} claims.",
        )
    return result
