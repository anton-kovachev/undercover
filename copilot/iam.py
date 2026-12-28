"""Offline least-privilege IAM policy synthesis for optional Copilot memory."""

import re
from typing import Any

from copilot.memory import HandlerMemoryConfig


def handler_memory_policy(
    config: HandlerMemoryConfig | None, *, account_id: str, region: str
) -> dict[str, Any]:
    """Synthesize only the configured handler-memory resource grants."""
    if config is None:
        return {"Version": "2012-10-17", "Statement": []}
    if not re.fullmatch(r"\d{12}", account_id) or not re.fullmatch(
        r"[a-z0-9-]+", region
    ):
        raise ValueError("A valid AWS account and region are required.")
    handler_objects = (
        f"arn:aws:s3:::{config.object_bucket}/{config.object_prefix}/handlers/*"
    )
    index = (
        f"arn:aws:s3vectors:{region}:{account_id}:bucket/{config.vector_bucket}"
        f"/index/{config.vector_index}"
    )
    endpoint = (
        f"arn:aws:sagemaker:{region}:{account_id}:endpoint/{config.embedding_endpoint}"
    )
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject"],
                "Resource": [handler_objects],
            },
            {
                "Effect": "Allow",
                "Action": [
                    "s3vectors:PutVectors",
                    "s3vectors:QueryVectors",
                ],
                "Resource": [index],
            },
            {
                "Effect": "Allow",
                "Action": ["sagemaker:InvokeEndpoint"],
                "Resource": [endpoint],
            },
        ],
    }
