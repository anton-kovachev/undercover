"""Structured, content-free operational logging helpers."""

import json
import logging
import uuid

LogValue = str | int | float | bool | None


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: LogValue,
) -> None:
    """Write one JSON event containing only explicitly supplied scalar fields."""
    logger.log(
        level,
        json.dumps(
            {"event": event, **fields},
            separators=(",", ":"),
            sort_keys=True,
        ),
    )


def copilot_trace_id(conversation_id: str, turn_id: str) -> str:
    """Return a stable opaque correlation ID for one Copilot turn."""
    seed = f"undercover-copilot:{conversation_id}:{turn_id}"
    return uuid.uuid5(uuid.NAMESPACE_URL, seed).hex
