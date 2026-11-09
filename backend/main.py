"""The UnderCover backend."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.database import Database
from backend.routes import agent, claims, reference, workflow
from backend.runner import AgentRunner, run_real_agent
from backend.seed import seed
from backend.settings import DATA_DIR, Settings, load_settings
from backend.workflow import WorkflowError


def create_app(
    settings: Settings | None = None, runner: AgentRunner = run_real_agent
) -> FastAPI:
    """Build the app for the given settings and agent runner."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=settings.log_level)
        db = Database(settings.database_path)
        seed(db, DATA_DIR)
        app.state.db = db
        yield
        db.close()

    app = FastAPI(title="UnderCover", lifespan=lifespan)
    app.state.runner = runner
    app.include_router(claims.router)
    app.include_router(reference.router)
    app.include_router(workflow.router)
    app.include_router(agent.router)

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
