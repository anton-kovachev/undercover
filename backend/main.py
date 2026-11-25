"""The UnderCover backend."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.database import Database
from backend.routes import (
    agent,
    breakers,
    claims,
    configuration,
    dispatches,
    evaluations,
    harness,
    improvement,
    knowledge,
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


def create_app(
    settings: Settings | None = None,
    runner: AgentRunner = run_real_agent,
    resume_runner: ResumeRunner | None = None,
    dispatch_runner: DispatchRunner = start_dispatch,
    resume_dispatch_runner: ResumeDispatchRunner = resume_dispatch,
) -> FastAPI:
    """Build the app for the given settings and agent runner."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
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
            durable=bool(settings.agent_url),
        )
        seed(db, DATA_DIR)
        app.state.db = db
        yield
        db.close()

    app = FastAPI(title="UnderCover", lifespan=lifespan)
    app.state.settings = settings
    app.state.runner = runner
    app.state.dispatch_runner = dispatch_runner
    app.state.resume_dispatch_runner = resume_dispatch_runner
    app.state.durable = bool(settings.agent_url)
    app.state.resume_runner = resume_runner or (
        resume_durable_agent if settings.agent_url else None
    )
    app.include_router(harness.router)
    app.include_router(breakers.router)
    app.include_router(knowledge.router)
    app.include_router(claims.router)
    app.include_router(configuration.router)
    app.include_router(reference.router)
    app.include_router(workflow.router)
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

    return app


app = create_app()
