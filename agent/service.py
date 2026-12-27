"""The standalone durable claim-agent service."""

import logging
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from threading import Event, Lock, Thread
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from agent.api import BackendApi, BackendError, WorkLeaseLost, WorkOwner, backend_client
from agent.claim_lease import maintain_claim_capability, maintain_claim_lease
from agent.dispatcher import run_dispatch
from agent.graph import build_graph, run_durable
from agent.improver import (
    build_improver,
    checkpointer,
    decision_payload,
    drive,
    start_payload,
    thread_id,
)
from agent.improver_api import ImproverApi
from agent.main import current_model, model_for, screening_model

logger = logging.getLogger(__name__)

WORK_HEARTBEAT_SECONDS = 60.0


def _release_failure_context(error: Exception) -> str:
    """Return a safe summary of a capability-release failure."""
    if isinstance(error, BackendError):
        return f"backend HTTP {error.status_code}"
    return type(error).__name__


@dataclass(frozen=True)
class WorkContext:
    """Local lease controls for one owned worker."""

    owner: WorkOwner
    check: Callable[[], None]
    verify: Callable[[], None]


def _heartbeat_work(owner: WorkOwner) -> None:
    client = backend_client()
    try:
        BackendApi(client).heartbeat_work(owner)
    finally:
        client.close()


def release_work(owner: WorkOwner) -> None:
    """Release a terminal work lease; completion may already have released it."""
    client = backend_client()
    try:
        try:
            BackendApi(client).release_work(owner)
        except BackendError as error:
            if error.status_code != 409:  # noqa: PLR2004
                raise
    finally:
        client.close()


def fail_work(owner: WorkOwner, reason: str) -> None:
    """Stop only a failed worker still owned by this lease."""
    client = backend_client()
    try:
        BackendApi(client).fail_work(owner, reason)
    finally:
        client.close()


@contextmanager
def maintain_work(
    owner: WorkOwner,
) -> Iterator[tuple[Callable[[], None], Callable[[], None]]]:
    """Renew owned work until its worker ends, and stop on an uncertain renewal."""
    stopped, lost = Event(), Event()

    def check() -> None:
        if lost.is_set():
            raise WorkLeaseLost("The global work lease could not be renewed")

    def verify() -> None:
        check()
        try:
            _heartbeat_work(owner)
        except Exception as error:
            lost.set()
            raise WorkLeaseLost("The global work lease could not be renewed") from error

    def heartbeat() -> None:
        while not stopped.wait(WORK_HEARTBEAT_SECONDS):
            try:
                verify()
            except WorkLeaseLost:
                logger.warning("Lost global %s work lease", owner.kind)
                return

    thread = Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield check, verify
    finally:
        stopped.set()
        thread.join()
        try:
            release_work(owner)
        except Exception:
            logger.exception("Could not release global %s work", owner.kind)


def prepare_owned_run(run_id: str, lease_token: str) -> WorkOwner:
    """Identify a backend-created run and verify the submitted ownership."""
    client = backend_client()
    try:
        api = BackendApi(client)
        try:
            record = api.get_queue_run(run_id)
            kind: Literal["dispatch", "evaluation"] = "dispatch"
        except BackendError as error:
            if error.status_code != 404:  # noqa: PLR2004
                raise
            record = api.get_evaluation(run_id)
            kind = "evaluation"
        if record["status"] != "running":
            raise HTTPException(409, "The run is not running")
        owner = WorkOwner(kind, run_id, lease_token)
        api.heartbeat_work(owner)
        return owner
    finally:
        client.close()


def prepare_owned_round(
    round_id: str, lease_token: str, proposal_id: str | None = None
) -> WorkOwner:
    """Verify an open backend-created round and any recorded proposal review."""
    client = backend_client()
    try:
        api = ImproverApi(client)
        record = api.get_round(round_id)
        if record["status"] not in {"running", "evaluating"}:
            raise HTTPException(409, "The round is not working")
        owner = WorkOwner("round", round_id, lease_token)
        BackendApi(client).heartbeat_work(owner)
        if proposal_id is not None:
            proposal = next(
                (p for p in api.proposals(round_id) if p["proposal_id"] == proposal_id),
                None,
            )
            if proposal is None or proposal["status"] not in {"approved", "rejected"}:
                raise HTTPException(409, "The proposal has no saved review")
        return owner
    finally:
        client.close()


def _execute_owned_run(owner: WorkOwner) -> None:
    with maintain_work(owner) as (check, verify):
        verify()
        if owner.kind == "evaluation":
            execute_evaluation(
                owner.work_id,
                lambda: _evaluation_should_stop(owner.work_id),
                owner,
                check,
                verify,
            )
            return
        client = backend_client()
        try:
            api = BackendApi(client, owner=owner, check_work=check, verify_work=verify)
            run = api.get_queue_run(owner.work_id)
            run_dispatch(api, owner.work_id, int(run["concurrency"]))
        finally:
            client.close()


def work_owned_run(owner: WorkOwner) -> None:
    """Run one backend-created dispatch or evaluation under its lease."""
    try:
        _execute_owned_run(owner)
    except WorkLeaseLost:
        raise
    except Exception:
        reason = f"The agent could not finish the {owner.kind}"
        try:
            if owner.kind == "evaluation":
                client = backend_client()
                try:
                    BackendApi(client, owner=owner).stop_evaluation(
                        owner.work_id, reason
                    )
                finally:
                    client.close()
            else:
                fail_work(owner, reason)
        except Exception:
            logger.exception("Could not stop the failed %s", owner.kind)
            if owner.kind == "evaluation":
                try:
                    fail_work(owner, reason)
                except Exception:
                    logger.exception("Could not fail the evaluation work")
        raise


def work_owned_round(owner: WorkOwner, proposal_id: str | None = None) -> None:
    """Run or carry on a backend-created improvement round under its lease."""
    try:
        with maintain_work(owner) as (check, verify):
            verify()
            _work_round(
                owner.work_id,
                context=WorkContext(owner, check, verify),
                proposal_id=proposal_id,
            )
    except WorkLeaseLost:
        raise
    except Exception:
        try:
            fail_work(owner, "The agent could not finish the round")
        except Exception:
            logger.exception("Could not stop the failed round")
        raise


class ResumeRequest(BaseModel):
    """A saved handler answer used to resume one claim."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    status: Literal["approved", "rejected"]
    handler_id: str = Field(min_length=1)
    rejection_note: str = ""


class ClaimResumeRequest(BaseModel):
    """A claim whose saved handler answer should resume its graph."""

    claim_id: str = Field(min_length=1)


class RunRequest(BaseModel):
    """A request to start one durable claim thread."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


_resume_pool = ThreadPoolExecutor(max_workers=4)
_resume_lock = Lock()
_resuming_claims: set[str] = set()
_improver_saver: dict[str, object] = {}


def health() -> dict[str, str]:
    """Check that the agent service is running."""
    return {"status": "ok"}


def _run(  # noqa: C901
    request: RunRequest | ResumeRequest,
    answer: dict[str, object] | None,
    lease_token: str | None = None,
    claim_capability: str | None = None,
) -> str:
    client = backend_client()
    try:
        api = BackendApi(client)
        if isinstance(request, RunRequest):
            api = api.for_claim(request.claim_id, request.claim_lease_token)
            claim_capability = request.claim_lease_token
        elif claim_capability:
            api = api.for_claim(request.claim_id, claim_capability)
        thread_id = request.thread_id
        if answer is None:
            claim = api.get_claim(request.claim_id)
            if claim["status"] == "waiting":
                started = api.start_claim(request.claim_id)
                thread_id = str(started["thread_id"])
        with ExitStack() as stack:
            events: list[Event] = []
            if claim_capability:
                events.append(
                    stack.enter_context(
                        maintain_claim_capability(
                            api, request.claim_id, claim_capability
                        )
                    )
                )
            if lease_token:
                events.append(
                    stack.enter_context(
                        maintain_claim_lease(api, request.claim_id, lease_token)
                    )
                )

            def control() -> None:
                if any(lost.is_set() for lost in events):
                    raise RuntimeError("The claim lease could not be renewed")

            return run_durable(
                api,
                request.claim_id,
                thread_id,
                current_model(),
                answer,
                control=control if events else None,
                screening_llm=screening_model(),
            )
    finally:
        if claim_capability:
            try:
                BackendApi(client).release_claim_capability(
                    request.claim_id, claim_capability
                )
            except Exception as error:
                logger.warning(
                    "Could not release claim capability for %s (%s)",
                    request.claim_id,
                    _release_failure_context(error),
                )
        client.close()


def run(request: RunRequest) -> dict[str, str]:
    """Start or resume one claim's durable graph."""
    return {"result": _run(request, None)}


def resume(request: ResumeRequest) -> dict[str, str]:
    """Resume one claim after a saved handler answer."""
    token = None
    capability = None
    if request.status == "rejected":
        saved = _saved_claim_resume(request.claim_id)
        if saved != request:
            raise HTTPException(
                409, "The handler answer does not match the saved claim"
            )
        token = uuid.uuid4().hex
        client = backend_client()
        try:
            claim = BackendApi(client).take_sent_back_claim(request.claim_id, token)
            capability = str(claim["claim_lease_token"])
        except BackendError as error:
            raise HTTPException(error.status_code, error.detail) from error
        finally:
            client.close()
    else:
        client = backend_client()
        try:
            claim = BackendApi(client).take_signed_off_claim(request.claim_id)
            capability = str(claim["claim_lease_token"])
        finally:
            client.close()
    answer: dict[str, object] = {
        "status": request.status,
        "handler": request.handler_id,
        "rejection_note": request.rejection_note,
    }
    return {"result": _run(request, answer, token, capability)}


def resume_claim(request: ClaimResumeRequest) -> dict[str, str]:
    """Accept a paused claim and resume it with its recorded handler answer."""
    with _resume_lock:
        if request.claim_id in _resuming_claims:
            raise HTTPException(409, "The claim is already being resumed")
        _resuming_claims.add(request.claim_id)
    try:
        resume_request = _saved_claim_resume(request.claim_id)
        token = None
        capability = None
        if resume_request.status == "rejected":
            token = uuid.uuid4().hex
            client = backend_client()
            try:
                claim = BackendApi(client).take_sent_back_claim(request.claim_id, token)
                capability = str(claim["claim_lease_token"])
            except BackendError as error:
                raise HTTPException(error.status_code, error.detail) from error
            finally:
                client.close()
        else:
            client = backend_client()
            try:
                claim = BackendApi(client).take_signed_off_claim(request.claim_id)
                capability = str(claim["claim_lease_token"])
            finally:
                client.close()
        _resume_pool.submit(_resume_saved_claim, resume_request, token, capability)
    except Exception:
        with _resume_lock:
            _resuming_claims.discard(request.claim_id)
        raise
    return {"status": "accepted"}


def _saved_claim_resume(claim_id: str) -> ResumeRequest:
    client = backend_client()
    try:
        api = BackendApi(client)
        claim = api.get_claim(claim_id)
        thread = claim.get("thread_id")
        status = claim.get("sign_off_status")
        handler = claim.get("signed_off_by")
        if not thread or status not in {"approved", "rejected"} or not handler:
            raise HTTPException(409, "The claim has no saved handler answer")
        graph = build_graph(
            api,
            current_model(),
            thread_id=str(thread),
            claim_id=claim_id,
            screening_llm=screening_model(),
        )
        snapshot = graph.get_state({"configurable": {"thread_id": str(thread)}})
        if not snapshot.interrupts:
            raise HTTPException(409, "The claim is not paused for sign-off")
        return ResumeRequest(
            claim_id=claim_id,
            thread_id=str(thread),
            status=status,
            handler_id=str(handler),
            rejection_note=str(claim.get("sign_off_note") or ""),
        )
    finally:
        client.close()


def _resume_saved_claim(
    request: ResumeRequest, token: str | None = None, capability: str | None = None
) -> None:
    try:
        _run(
            request,
            {
                "status": request.status,
                "handler": request.handler_id,
                "rejection_note": request.rejection_note,
            },
            token,
            capability,
        )
    except Exception:
        logger.exception("Could not resume claim %s", request.claim_id)
    finally:
        with _resume_lock:
            _resuming_claims.discard(request.claim_id)


def execute_evaluation(  # noqa: C901, PLR0915
    evaluation_id: str,
    should_stop: Callable[[], bool],
    owner: WorkOwner | None = None,
    check_work: Callable[[], None] | None = None,
    verify_work: Callable[[], None] | None = None,
) -> bool:
    """Decide every claim of an evaluation; return False if it was stopped early."""
    control_client = backend_client()
    try:
        control_api = BackendApi(
            control_client, owner=owner, check_work=check_work, verify_work=verify_work
        )
        evaluation_record = control_api.get_evaluation(evaluation_id)
        version = int(evaluation_record["configuration_version"])
        llm = model_for(control_api.get_run_configuration(version))
    finally:
        control_client.close()
    stopped = Event()

    def work_claim(claim: dict[str, object]) -> None:
        if stopped.is_set() or should_stop():
            stopped.set()
            return
        worker_client = backend_client()
        worker_api = BackendApi(worker_client, version, owner, check_work, verify_work)
        copy_id = str(claim["copy_claim_id"])
        try:
            try:
                started = worker_api.start_claim(copy_id)
                worker_api = worker_api.for_claim(
                    copy_id, str(started["claim_lease_token"])
                )
                thread_id = str(started["thread_id"])
                with maintain_claim_capability(
                    worker_api, copy_id, worker_api.claim_token(copy_id)
                ) as lost:

                    def control() -> None:
                        if lost.is_set():
                            raise WorkLeaseLost("The claim capability was lost")
                        if check_work is not None:
                            check_work()

                    run_durable(
                        worker_api,
                        copy_id,
                        thread_id,
                        llm,
                        evaluation_id=evaluation_id,
                        round_id=evaluation_record.get("round_id"),
                        control=control,
                    )
                current = worker_api.get_claim(copy_id)
                result = {
                    "decision": current.get("decision"),
                    "payout": current.get("payout"),
                    "reason": current.get("reason"),
                    "status": current.get("status", "completed"),
                    "cost": 0,
                    "duration_seconds": 0,
                }
            except Exception as error:
                if check_work is not None:
                    check_work()
                result = {
                    "decision": None,
                    "payout": None,
                    "reason": str(error),
                    "status": "error",
                    "cost": 0,
                    "duration_seconds": 0,
                }
            worker_api.record_evaluation_result(evaluation_id, copy_id, result)
        finally:
            if worker_api.claim_id == copy_id and worker_api.claim_lease_token:
                try:
                    BackendApi(worker_client).release_claim_capability(
                        copy_id, worker_api.claim_lease_token
                    )
                except Exception as error:
                    logger.warning(
                        "Could not release claim capability for %s (%s)",
                        copy_id,
                        _release_failure_context(error),
                    )
            worker_client.close()

    with ThreadPoolExecutor(
        max_workers=int(evaluation_record.get("concurrency", 1))
    ) as workers:
        futures = [
            workers.submit(work_claim, claim)
            for claim in evaluation_record.get("claims", [])
        ]
        for future in as_completed(futures):
            future.result()
    finish_client = backend_client()
    try:
        finish_api = BackendApi(
            finish_client, owner=owner, check_work=check_work, verify_work=verify_work
        )
        if stopped.is_set():
            if (
                owner is None
                or finish_api.get_evaluation(evaluation_id)["status"] == "running"
            ):
                finish_api.stop_evaluation(
                    evaluation_id,
                    "Stopped at the spending limit or when the round closed",
                )
            return False
        finish_api.complete_evaluation(evaluation_id)
        return True
    finally:
        finish_client.close()


def _evaluation_should_stop(evaluation_id: str) -> bool:
    """Stop launching new claims once a handler or restart has stopped the run."""
    client = backend_client()
    try:
        record = BackendApi(client).get_evaluation(evaluation_id)
        return record["status"] != "running"
    finally:
        client.close()


def _saver() -> object:
    """Share one improver checkpointer between rounds."""
    if "saver" not in _improver_saver:
        _improver_saver["saver"] = checkpointer()
    return _improver_saver["saver"]


def _should_stop(round_id: str) -> bool:
    """Stop an improver evaluation once its round is closed or out of budget."""
    client = backend_client()
    try:
        round_record = ImproverApi(client).get_round(round_id)
        budget = round_record["settings_snapshot"]["round_budget"]
        closed = round_record["status"] in {"finished", "stopped", "error"}
        return closed or round_record["cost"] >= budget
    finally:
        client.close()


def _saved_decision(api: ImproverApi, round_id: str, request: object) -> object | None:
    """Find the handler's recorded answer to the proposal the improver awaits."""
    names = {"propose_change": "configuration", "propose_recipe": "recipe"}
    action = request["action_requests"][0]  # type: ignore[index]
    for proposal in api.proposals(round_id):
        if proposal["kind"] == names[action["name"]]:
            if proposal["status"] == "pending":
                return None
            return decision_payload(
                proposal["status"] == "approved", proposal.get("handler_reason") or ""
            )
    return None


def describe_failure(error: Exception) -> str:
    """Say what failed, not just the bare exception text."""
    detail = f"{type(error).__name__}: {error}"
    request = getattr(error, "request", None)
    if request is not None:
        detail += f" while calling {request.method} {request.url.path}"
    return detail


_WAITING = object()


def _round_payload(  # noqa: PLR0913, PLR0917
    api: ImproverApi,
    graph: object,
    round_id: str,
    round_record: dict,
    resume: object | None,
    context: WorkContext | None,
    proposal_id: str | None,
) -> object | None:
    config = {"configurable": {"thread_id": thread_id(round_id)}}
    state = graph.get_state(config)  # type: ignore[attr-defined]
    if proposal_id is not None:
        if not state.interrupts:
            raise RuntimeError("The improver is not waiting for a proposal review")
        request = state.interrupts[0].value["action_requests"][0]
        kind = {"propose_change": "configuration", "propose_recipe": "recipe"}[
            request["name"]
        ]
        proposal = next(
            (p for p in api.proposals(round_id) if p["proposal_id"] == proposal_id),
            None,
        )
        if proposal is None or proposal["kind"] != kind:
            raise RuntimeError("The review does not match the waiting proposal")
        proposal = api.activate_review(proposal_id)
        return decision_payload(
            proposal["status"] == "approved", proposal.get("handler_reason") or ""
        )
    if resume is not None:
        return resume
    if not state.values:
        return start_payload(round_record)
    if state.interrupts:
        if context is not None:
            raise RuntimeError("A proposal review must be activated first")
        answer = _saved_decision(api, round_id, state.interrupts[0].value)
        return answer if answer is not None else _WAITING
    return None


def _work_round(
    round_id: str,
    resume: object | None = None,
    *,
    context: WorkContext | None = None,
    proposal_id: str | None = None,
) -> None:
    """Run or resume the improver for one round until it waits or finishes."""
    client = backend_client()
    try:
        api = (
            ImproverApi(
                client,
                owner=context.owner,
                check_work=context.check,
                verify_work=context.verify,
            )
            if context
            else ImproverApi(client)
        )
        round_record = api.get_round(round_id)
        recipe = api.get_recipe(int(round_record["recipe_version"]))["recipe"]

        def evaluate(evaluation_id: str) -> bool:
            return execute_evaluation(
                evaluation_id,
                lambda: _should_stop(round_id),
                context.owner if context else None,
                context.check if context else None,
                context.verify if context else None,
            )

        graph = build_improver(api, str(recipe), round_id, evaluate, saver=_saver())
        payload = _round_payload(
            api, graph, round_id, round_record, resume, context, proposal_id
        )
        if payload is _WAITING:
            return
        if drive(graph, api, round_id, payload) == "done":
            api.finish(round_id)
    except WorkLeaseLost:
        logger.warning("Stopped improvement round after losing its work lease")
    except Exception as error:
        logger.exception("Improvement round %s failed", round_id)
        failure_client = backend_client()
        try:
            failure_api = (
                ImproverApi(
                    failure_client,
                    owner=context.owner,
                    check_work=context.check,
                    verify_work=context.verify,
                )
                if context
                else ImproverApi(failure_client)
            )
            failure_api.fail(round_id, describe_failure(error))
        except Exception:
            logger.exception("Could not persist failure for round %s", round_id)
        finally:
            failure_client.close()
    finally:
        client.close()


if __name__ == "__main__":
    from agent.__main__ import serve_local

    serve_local()
