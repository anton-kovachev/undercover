"""The backend in durable mode, for end-to-end tests of sign-off dispatch.

Unlike `demo_app`, this configures an `agent_url` so sign-off dispatches to
the stand-in agent service (see `agent/standin.py`) instead of deciding and
paying synchronously in process.
"""

import os

from backend.main import create_app
from backend.settings import Environment, Settings

os.environ.setdefault("UNDERCOVER_API_KEY", "demo-agent-key")

app = create_app(
    Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://127.0.0.1:8101",
        log_level="WARNING",
        allow_sqlite=True,
        agent_url="http://127.0.0.1:8003",
        api_key=os.environ["UNDERCOVER_API_KEY"],
    )
)
