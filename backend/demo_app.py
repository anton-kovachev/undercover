"""The backend with the scripted demo agent, for use without an API key."""

from agent.demo import demo_runner
from backend.main import create_app

app = create_app(runner=demo_runner)
