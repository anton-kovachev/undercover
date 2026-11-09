"""The documents the backend serves as text."""

from pathlib import Path

from backend.settings import DATA_DIR

INSTRUCTIONS_PATH = Path(__file__).resolve().parent / "instructions.md"
POLICY_WORDING_PATH = DATA_DIR / "policy_wording.md"


def read_instructions() -> str:
    """Return the agent's instructions."""
    return INSTRUCTIONS_PATH.read_text(encoding="utf-8")


def read_policy_wording() -> str:
    """Return the policy wording."""
    return POLICY_WORDING_PATH.read_text(encoding="utf-8")
