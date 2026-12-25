"""Model-free e2e agent adapter for backend-issued work."""

from threading import Lock, Thread
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from agent.api import BackendApi, WorkOwner, backend_client
from agent.demo import DemoModel
from agent.dispatcher import run_dispatch
from agent.main import run_with_api
from backend import invocation
from backend.demo_app import app
from backend.dependencies import AgentKeyDep

_lock = Lock()
_invocations: dict[tuple[str, str], dict[str, object]] = {}
_hold_dispatch = False
router = APIRouter()


class DispatchMode(BaseModel):
    hold: bool


def _run_demo_dispatch(payload: dict[str, object]) -> None:
    owner = WorkOwner("dispatch", str(payload["run_id"]), str(payload["lease_token"]))
    client = backend_client()
    api = BackendApi(client, owner=owner)
    try:
        run = api.get_queue_run(owner.work_id)
        run_dispatch(
            api,
            owner.work_id,
            int(run["concurrency"]),
            llm_factory=DemoModel,
            worker=lambda api, claim, thread, llm: run_with_api(
                api, claim, thread, llm, 0
            ),
        )
    except Exception:
        api.fail_work(owner, "The scripted e2e dispatcher failed")
        raise
    finally:
        client.close()


def _invoke(payload: dict[str, object]) -> dict[str, Any]:
    operation = str(payload["operation"])
    work_id = str(payload.get("run_id") or payload.get("round_id"))
    with _lock:
        _invocations[(operation, work_id)] = dict(payload)
        hold = _hold_dispatch
    if operation == "work_run" and work_id.startswith("RUN-") and not hold:
        Thread(target=_run_demo_dispatch, args=(dict(payload),), daemon=True).start()
    return {"accepted": True}


invocation.invoke_agent = _invoke


@router.post("/__e2e/dispatch-mode")
def dispatch_mode(mode: DispatchMode, _: AgentKeyDep) -> None:
    global _hold_dispatch  # noqa: PLW0603
    with _lock:
        _hold_dispatch = mode.hold


@router.get("/__e2e/invocations/{operation}/{work_id}")
def get_invocation(operation: str, work_id: str, _: AgentKeyDep) -> dict[str, object]:
    with _lock:
        payload = _invocations.get((operation, work_id))
    if payload is None:
        raise HTTPException(404, "No such invocation")
    return payload


app.router.routes[0:0] = router.routes
