"""The UnderCover backend."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mangum import Mangum
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import Scope

from backend import invocation
from backend.database import Database
from backend.dependencies import SharedAccessDep
from backend.routes import (
    agent,
    breakers,
    claims,
    configuration,
    copilot,
    dispatches,
    evaluations,
    harness,
    improvement,
    item_backfill,
    item_memory,
    memory,
    memory_cleanup,
    reference,
    usage,
    workflow,
)
from backend.runner import (
    AgentRunner,
    DispatchRunner,
    ResumeDispatchRunner,
    ResumeRunner,
    resume_dispatch,
    resume_durable_agent,
    run_real_agent,
    start_dispatch,
)
from backend.seed import seed
from backend.settings import DATA_DIR, Settings, load_settings
from backend.workflow import WorkflowError


class DashboardFiles(StaticFiles):
    """Serve exported pages and the client route shell for dynamic details."""

    DYNAMIC_DETAIL_SEGMENTS = 2

    async def get_response(self, path: str, scope: Scope) -> Response:
        route = path.rstrip("/")
        if route:
            try:
                page = await super().get_response(f"{route}.html", scope)
            except StarletteHTTPException as error:
                if error.status_code != HTTPStatus.NOT_FOUND:
                    raise
            else:
                if page.status_code != HTTPStatus.NOT_FOUND:
                    return page

        if self._is_dynamic_detail(route):
            return await super().get_response("index.html", scope)
        return await super().get_response(path, scope)

    @staticmethod
    def _is_dynamic_detail(path: str) -> bool:
        """Return whether a missing path is a claim or evaluation detail URL."""
        parts = path.split("/")
        return (
            len(parts) == DashboardFiles.DYNAMIC_DETAIL_SEGMENTS
            and parts[0] in {"claims", "scoreboard"}
            and bool(parts[1])
        )


def create_app(  # noqa: C901, PLR0915
    settings: Settings | None = None,
    runner: AgentRunner | None = None,
    resume_runner: ResumeRunner | None = None,
    dispatch_runner: DispatchRunner = start_dispatch,
    resume_dispatch_runner: ResumeDispatchRunner = resume_dispatch,
) -> FastAPI:
    """Build the app for the given settings and agent runner."""
    settings = settings or load_settings()

    def open_database() -> Database:
        """Open and seed the database the app runs on."""
        logging.basicConfig(level=settings.log_level)
        if not settings.database_url and not settings.allow_sqlite:
            raise RuntimeError(
                "DATABASE_URL is required for the UnderCover application. "
                "SQLite is available only for isolated tests and the demo app."
            )
        database = settings.database_url or settings.database_path
        if not database:
            raise RuntimeError("DATABASE_URL must name a PostgreSQL database.")
        db = Database(
            database,
            durable=bool(settings.agent_url or os.getenv("UNDERCOVER_AGENT_RUNTIME")),
        )
        seed(db, DATA_DIR)
        return db

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = open_database()
        app.state.db = db
        yield
        db.close()

    app = FastAPI(title="UnderCover", lifespan=lifespan)
    app.state.settings = settings
    app.state.open_database = open_database
    app.state.runner = runner if runner is not None else run_real_agent
    app.state.dispatch_runner = dispatch_runner
    app.state.resume_dispatch_runner = resume_dispatch_runner
    app.state.durable = bool(
        settings.agent_url or os.getenv("UNDERCOVER_AGENT_RUNTIME")
    )
    app.state.resume_runner = resume_runner or (
        resume_durable_agent if app.state.durable else None
    )
    app.state.copilot_turn_runner = invocation.invoke_copilot
    app.state.copilot_resumer = invocation.invoke_copilot
    app.include_router(harness.router)
    app.include_router(breakers.router)
    app.include_router(claims.router)
    app.include_router(copilot.router)
    app.include_router(configuration.router)
    app.include_router(reference.router)
    app.include_router(workflow.router)
    app.include_router(memory.router)
    app.include_router(memory_cleanup.cleanup_router)
    app.include_router(memory_cleanup.publisher_router)
    app.include_router(item_backfill.router)
    app.include_router(item_memory.router)
    app.include_router(agent.bulk_router)
    app.include_router(agent.router)
    app.include_router(usage.router)
    app.include_router(dispatches.router)
    app.include_router(evaluations.router)
    app.include_router(improvement.router)

    @app.exception_handler(WorkflowError)
    def workflow_error(_: Request, error: WorkflowError) -> JSONResponse:
        return JSONResponse({"detail": error.message}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
        problems = [
            {"loc": problem["loc"], "msg": problem["msg"]} for problem in error.errors()
        ]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.get("/api/health", operation_id="health")
    def health() -> dict[str, str]:
        """Check that the backend is running."""
        return {"status": "ok"}

    @app.get("/api/agent/openapi.json", operation_id="agent_openapi")
    def agent_openapi(_: SharedAccessDep) -> dict[str, object]:
        """Return the claim agent's operations for an API Gateway."""
        allowed = {
            "get_claim",
            "get_policy",
            "get_claim_history",
            "calculate_payout",
            "record_decision",
            "pay_claim",
        }
        schema = get_openapi(
            title="UnderCover Agent API",
            version="1.0.0",
            routes=app.routes,
        )
        paths = schema.get("paths", {})
        if isinstance(paths, dict):
            filtered: dict[str, object] = {}
            for path, operations in paths.items():
                if not isinstance(operations, dict):
                    continue
                selected = {
                    method: operation
                    for method, operation in operations.items()
                    if isinstance(operation, dict)
                    and operation.get("operationId") in allowed
                }
                if selected:
                    filtered[path] = selected
            schema["paths"] = filtered
        schema.pop("servers", None)
        return schema

    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    def unknown_api_path(path: str) -> JSONResponse:
        """Return JSON for unknown API paths when the dashboard is mounted."""
        del path
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    dashboard_dir = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
    if dashboard_dir.is_dir():
        app.mount(
            "/",
            DashboardFiles(directory=dashboard_dir, html=True),
            name="dashboard",
        )

    return app


app = create_app()
_mangum_handler = Mangum(app, lifespan="off")


def handler(event: dict[str, Any], context: Any) -> Any:
    """Handle a Lambda request even after a test client closed its event loop."""
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    return _mangum_handler(event, context)
