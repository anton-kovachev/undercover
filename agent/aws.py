"""AWS settings shared by the agent's Gateway and memory clients."""

import os


def aws_region() -> str:
    """Use the configured region or the course's default region."""
    return os.getenv("AWS_REGION") or "eu-north-1"
