"""Customer memory in S3 objects with an S3 Vectors index.

The object is the truth; the vector only finds it. Memory is off unless every
setting is present, and a partial set of settings is a configuration error.
"""

import hashlib
import json
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError

from agent.api import BackendApi, BackendError
from agent.aws import aws_region

SETTINGS = (
    "UNDERCOVER_MEMORY_BUCKET",
    "UNDERCOVER_MEMORY_VECTOR_BUCKET",
    "UNDERCOVER_MEMORY_INDEX",
    "UNDERCOVER_MEMORY_ENDPOINT",
    "UNDERCOVER_MEMORY_DIMENSION",
)
DIMENSION = 384
MAX_DIMENSION = 4096
MAX_RESULTS = 100
NOT_FOUND = {"NoSuchKey", "404", "NotFound"}
IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]+$")
SAFE_FIELDS = ("claim_type", "decision", "payout", "reason", "policy_section")


class MemoryConfigError(ValueError):
    """Some, but not all, of the memory settings are present."""


@dataclass(frozen=True)
class MemoryConfig:
    """The resources one customer memory uses."""

    object_bucket: str
    vector_bucket: str
    index: str
    endpoint: str
    dimension: int = DIMENSION

    def __post_init__(self) -> None:
        if not all((self.object_bucket, self.vector_bucket, self.index, self.endpoint)):
            raise MemoryConfigError("All S3 memory resource names are required.")
        if not 1 <= self.dimension <= MAX_DIMENSION:
            raise MemoryConfigError("The embedding dimension must be 1 to 4096.")


def config_from_env() -> MemoryConfig | None:
    """Return the configured memory, None when off, or raise on partial settings."""
    values = {name: os.getenv(name, "") for name in SETTINGS}
    if not any(values.values()):
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise MemoryConfigError(f"Memory settings are missing: {', '.join(missing)}.")
    return MemoryConfig(
        values[SETTINGS[0]],
        values[SETTINGS[1]],
        values[SETTINGS[2]],
        values[SETTINGS[3]],
        int(values[SETTINGS[4]]),
    )


def _identifier(value: str) -> str:
    if not IDENTIFIER.fullmatch(value) or value in {".", ".."}:
        raise ValueError("Memory identifiers use letters, digits, dot, _ and - only.")
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def summary(claim: dict[str, Any]) -> str:
    """A safe summary of a decided claim: structured fields only, never free text."""
    parts = [f"Claim {claim['claim_id']}"]
    parts.extend(
        f"{field.replace('_', ' ')}: {claim[field]}"
        for field in SAFE_FIELDS
        if claim.get(field) not in (None, "")
    )
    return "; ".join(parts)


class CustomerMemory:
    """Save and search one customer's memories, never another's."""

    def __init__(
        self,
        config: MemoryConfig,
        s3: Any,
        vectors: Any,
        runtime: Any,
        api: BackendApi | None = None,
    ) -> None:
        self.config = config
        self.s3 = s3
        self.vectors = vectors
        self.runtime = runtime
        self.api = api

    def key(self, customer_id: str, claim_id: str, task_id: str) -> str:
        """The immutable object key for one claim generation."""
        return (
            f"customers/{_identifier(customer_id)}/claim/{_identifier(claim_id)}/"
            f"{_identifier(task_id)}.json"
        )

    def embed(self, text: str) -> list[float]:
        """Embed text with the configured endpoint, validating the contract."""
        return self._embedding(text)

    def _embedding(self, text: str) -> list[float]:
        response = self.runtime.invoke_endpoint(
            EndpointName=self.config.endpoint,
            ContentType="application/json",
            Accept="application/json",
            Body=json.dumps({"inputs": text}).encode("utf-8"),
        )
        result = json.loads(response["Body"].read())
        if not (
            isinstance(result, list)
            and len(result) == 1
            and isinstance(result[0], list)
        ):
            raise ValueError("The embedding endpoint must return one pooled vector.")
        values = result[0]
        if (
            len(values) != self.config.dimension
            or any(
                isinstance(v, bool)
                or not isinstance(v, int | float)
                or not math.isfinite(v)
                for v in values
            )
            or not any(values)
        ):
            raise ValueError("The embedding endpoint returned an invalid vector.")
        return [float(value) for value in values]

    def _read(self, key: str) -> dict[str, Any] | None:
        try:
            response = self.s3.get_object(Bucket=self.config.object_bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in NOT_FOUND:
                return None
            raise
        record = json.loads(response["Body"].read())
        if not isinstance(record, dict):
            raise ValueError(f"Invalid memory object: {key}")
        return record

    def save(
        self,
        customer_id: str,
        claim_id: str,
        text: str,
        task_id: str,
        *,
        before_write: Callable[[], None] | None = None,
    ) -> None:
        """Stage an immutable generation before backend publication."""
        if not text.strip():
            raise ValueError("Memory text must not be empty.")
        key = self.key(customer_id, claim_id, task_id)
        record = {
            "customer_id": customer_id,
            "claim_id": claim_id,
            "text": text,
            "version": _digest(text),
            "task_id": task_id,
        }
        try:
            if before_write is not None:
                before_write()
            self.s3.put_object(
                Bucket=self.config.object_bucket,
                Key=key,
                Body=json.dumps(record).encode("utf-8"),
                ContentType="application/json",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] not in {"PreconditionFailed", "412"}:
                raise
            if self._read(key) != record:
                raise ValueError("A memory generation cannot be changed.") from error
        embedding = self._embedding(text)
        if before_write is not None:
            before_write()
        self.vectors.put_vectors(
            vectorBucketName=self.config.vector_bucket,
            indexName=self.config.index,
            vectors=[
                {
                    "key": _digest(f"{key}:{record['version']}"),
                    "data": {"float32": embedding},
                    "metadata": {
                        "customer_id": customer_id,
                        "claim_id": claim_id,
                        "object_key": key,
                        "version": record["version"],
                        "task_id": task_id,
                    },
                }
            ],
        )

    @staticmethod
    def _legacy_key(customer_id: str, claim_id: str) -> str:
        return (
            f"customers/{_identifier(customer_id)}/claim/{_identifier(claim_id)}.json"
        )

    def _head(self, customer_id: str, claim_id: str) -> dict[str, Any] | None:
        if self.api is None:
            raise RuntimeError(
                "Memory search requires the backend publication authority."
            )
        task = self.api.current_memory_task(claim_id)
        if task is None:
            return None
        if task.get("customer_id") != customer_id:
            raise ValueError("Memory task does not match its customer.")
        return task

    def _verified_record(
        self,
        customer_id: str,
        claim_id: str,
        task: dict[str, Any],
        task_id: str | None,
    ) -> dict[str, Any] | None:
        key = (
            self.key(customer_id, claim_id, task_id)
            if task_id is not None
            else self._legacy_key(customer_id, claim_id)
        )
        record = self._read(key)
        if record is None:
            return None
        text = record.get("text")
        if (
            record.get("customer_id") != customer_id
            or record.get("claim_id") != claim_id
            or (task_id is not None and record.get("task_id") != task_id)
            or not isinstance(text, str)
            or record.get("version") != _digest(text)
        ):
            raise ValueError("Memory object does not match its customer or version.")
        return record if text == summary(task["payload"]) else None

    def read_current(self, customer_id: str, claim_id: str) -> dict[str, Any]:
        """Read a verified current snapshot, or raise LookupError if none exists."""
        task = self._head(customer_id, claim_id)
        if task is not None:
            task_id = task.get("task_id")
            if isinstance(task_id, str):
                record = self._verified_record(customer_id, claim_id, task, task_id)
                if record is not None:
                    return record
            if task.get("legacy_allowed", True):
                record = self._verified_record(customer_id, claim_id, task, None)
                if record is not None:
                    return record
        raise LookupError(f"No current memory exists for claim {claim_id}.")

    def _verified(
        self, metadata: dict[str, Any], customer_id: str, exclude_claim: str | None
    ) -> str | None:
        if metadata.get("customer_id") != customer_id:
            raise ValueError("Vector search returned another customer's memory.")
        claim_id = metadata.get("claim_id")
        if not isinstance(claim_id, str):
            raise ValueError("Vector search returned invalid memory metadata.")
        if claim_id == exclude_claim:
            return None
        task = self._head(customer_id, claim_id)
        if task is None:
            return None
        task_id = metadata.get("task_id")
        if task_id is None and task.get("legacy_allowed", True):
            key = self._legacy_key(customer_id, claim_id)
        elif isinstance(task_id, str) and task_id == task.get("task_id"):
            key = self.key(customer_id, claim_id, task_id)
        else:
            return None
        if metadata.get("object_key") != key:
            raise ValueError("Vector search returned an invalid object key.")
        record = self._verified_record(customer_id, claim_id, task, task_id)
        if record is None:
            return None
        if record["version"] != metadata.get("version"):
            return None
        return str(record["text"])

    def search(
        self,
        customer_id: str,
        query: str,
        *,
        exclude_claim: str | None = None,
        limit: int = 5,
    ) -> list[str]:
        """Search one customer's memories, reading each from its object."""
        if self.api is None:
            raise RuntimeError(
                "Memory search requires the backend publication authority."
            )
        _identifier(customer_id)
        if not query.strip() or not 1 <= limit <= MAX_RESULTS:
            raise ValueError("A query and a limit between 1 and 100 are required.")
        results: list[str] = []
        token: str | None = None
        embedding = self._embedding(query)
        while len(results) < limit:
            request: dict[str, Any] = {
                "vectorBucketName": self.config.vector_bucket,
                "indexName": self.config.index,
                "topK": MAX_RESULTS,
                "queryVector": {"float32": embedding},
                "filter": {"customer_id": customer_id},
                "returnMetadata": True,
            }
            if token:
                request["nextToken"] = token
            response = self.vectors.query_vectors(**request)
            for vector in response.get("vectors", []):
                text = self._verified(
                    vector.get("metadata", {}), customer_id, exclude_claim
                )
                if text is not None and text not in results:
                    results.append(text)
                    if len(results) == limit:
                        break
            token = response.get("nextToken")
            if not token:
                break
        return results


def memory_from_env(api: BackendApi | None = None) -> CustomerMemory | None:
    """Build the configured memory with AWS clients, or None when it is off."""
    config = config_from_env()
    if config is None:
        return None
    import boto3  # noqa: PLC0415

    session = boto3.Session(region_name=aws_region())
    return CustomerMemory(
        config,
        session.client("s3"),
        session.client("s3vectors"),
        session.client("sagemaker-runtime"),
        api,
    )


def _finish_memory_task(
    api: BackendApi, task_id: str, error: str | None = None
) -> None:
    try:
        api.finish_memory_task(task_id, error)
    except BackendError as refusal:
        if refusal.status_code not in {404, 409}:
            raise


def _save_memory_task(
    api: BackendApi, memory: CustomerMemory, task: dict[str, Any]
) -> str | None:
    task_id = str(task["task_id"])
    claim_id = str(task["claim_id"])
    try:
        lease = api.acquire_memory_publisher(claim_id, "summary", task_id)
    except BackendError as refusal:
        if refusal.status_code in {404, 409}:
            return None
        raise
    try:
        try:
            memory.save(
                str(task["customer_id"]),
                claim_id,
                summary(task["payload"]),
                task_id,
                before_write=lambda: api.renew_memory_publisher(
                    claim_id, "summary", task_id, lease
                ),
            )
        except Exception as error:  # noqa: BLE001
            _finish_memory_task(api, task_id, str(error))
            return f"Memory for {claim_id} was not saved: {error}"
        _finish_memory_task(api, task_id)
        return None
    finally:
        api.release_memory_publisher(claim_id, "summary", task_id, lease)


def save_pending(
    api: BackendApi, memory: CustomerMemory, claim_id: str | None = None
) -> list[str]:
    """Save pending memory tasks, all or one claim's; return a warning per failure."""
    warnings: list[str] = []
    for task in api.memory_tasks():
        if claim_id is not None and task["claim_id"] != claim_id:
            continue
        warning = _save_memory_task(api, memory, task)
        if warning is not None:
            warnings.append(warning)
    return warnings
