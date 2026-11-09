"""The UnderCover backend."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.database import Database
from backend.routes import claims, reference
from backend.seed import seed
from backend.settings import DATA_DIR, Settings, load_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app for the given settings, or for the environment's."""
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
    app.include_router(claims.router)
    app.include_router(reference.router)

    @app.get("/api/health", operation_id="health")
    def health() -> dict[str, str]:
        """Check that the backend is running."""
        return {"status": "ok"}

    return app


app = create_app()
