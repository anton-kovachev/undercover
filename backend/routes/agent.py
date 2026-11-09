"""Starting the agent on a claim."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Request

from backend.dependencies import WorkflowDep
from backend.models import RunStarted

router = APIRouter(prefix="/api/claims/{claim_id}")


@router.post("/run", operation_id="run_agent")
def run_agent(
    claim_id: str,
    request: Request,
    background: BackgroundTasks,
    workflow: WorkflowDep,
) -> RunStarted:
    """Start the agent on a waiting claim."""
    workflow.start_run(claim_id)
    thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
    background.add_task(request.app.state.runner, claim_id, thread_id)
    return RunStarted(claim_id=claim_id, thread_id=thread_id)
