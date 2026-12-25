"""The backend with the scripted demo agent, for use without an API key."""

import os

from agent.demo import (
    demo_dispatch_runner,
    demo_resume_dispatch_runner,
    demo_runner,
    invoke_demo,
)
from backend import invocation
from backend.main import create_app
from backend.settings import Environment, Settings

os.environ.setdefault("UNDERCOVER_API_KEY", "demo-agent-key")
invocation.invoke_agent = invoke_demo

app = create_app(
    Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://127.0.0.1:8100",
        log_level="WARNING",
        allow_sqlite=True,
        api_key=os.environ["UNDERCOVER_API_KEY"],
    ),
    runner=demo_runner,
    dispatch_runner=demo_dispatch_runner,
    resume_dispatch_runner=demo_resume_dispatch_runner,
)
