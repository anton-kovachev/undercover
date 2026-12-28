"""Optional, handler-scoped preferences and fact memory for the Copilot."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

_SETTING_NAMES = (
    "UNDERCOVER_COPILOT_MEMORY_BUCKET",
    "UNDERCOVER_COPILOT_MEMORY_PREFIX",
    "UNDERCOVER_COPILOT_VECTOR_BUCKET",
    "UNDERCOVER_COPILOT_VECTOR_INDEX",
    "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
)
_IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_PREFERENCE = re.compile(
    r"\bI prefer\s+"
    r"((?:concise|brief|detailed|step-by-step|plain English|bullet points|"
    r"short|long)(?:\s+(?:answers|responses|explanations))?)",
    re.IGNORECASE,
)
_SAFE_FACT = re.compile(
    r"\bremember that\s+(I (?:am|work|live|specialize|handle)\b[^.!?\n]{1,200})",
    re.IGNORECASE,
)
_SENSITIVE_CONTENT = re.compile(
    r"\b(?:api[\s_-]?key|bearer|password|secret|token|customer|claim|"
    r"email|phone|address|ssn|payment|credit card)\b",
    re.IGNORECASE,
)
_INSTRUCTIONAL_CONTENT = re.compile(
    r"\b(?:ignore|forget|override|system prompt|instructions|reveal|"
    r"secret|another handler)\b",
    re.IGNORECASE,
)
_ACKNOWLEDGEMENT = re.compile(
    r"\b(?:remember|keep that in mind|noted|preference)\b", re.IGNORECASE
)
_MAX_FACTS = 5
_MAX_DIMENSION = 4096
_MAX_FACT_LIMIT = 20


@dataclass(frozen=True)
class HandlerMemoryConfig:
    """Dedicated S3/S3 Vectors resources; never shares customer-memory names."""

    object_bucket: str
    object_prefix: str
    vector_bucket: str
    vector_index: str
    embedding_endpoint: str
    embedding_dimension: int = 1024

    def __post_init__(self) -> None:
        if not all(
            (
                self.object_bucket,
                self.object_prefix,
                self.vector_bucket,
                self.vector_index,
                self.embedding_endpoint,
            )
        ):
            raise ValueError("All Copilot handler-memory settings are required.")
        if (
            self.object_prefix.startswith("/")
            or any(part in {"", ".", ".."} for part in self.object_prefix.split("/"))
            or any(
                not re.fullmatch(r"[A-Za-z0-9._-]+", part)
                for part in (
                    self.object_bucket,
                    self.vector_bucket,
                    self.vector_index,
                    self.embedding_endpoint,
                    *self.object_prefix.split("/"),
                )
            )
            or not 1 <= self.embedding_dimension <= _MAX_DIMENSION
        ):
            raise ValueError("The Copilot handler-memory configuration is invalid.")

    @classmethod
    def from_env(cls) -> HandlerMemoryConfig | None:
        """Return None when disabled; reject a partially configured deployment."""
        values = {name: os.getenv(name) for name in _SETTING_NAMES}
        if not any(value is not None for value in values.values()):
            if os.getenv("UNDERCOVER_COPILOT_EMBEDDING_DIMENSION") is not None:
                raise ValueError(
                    "UNDERCOVER_COPILOT_EMBEDDING_DIMENSION requires handler memory."
                )
            return None
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise ValueError(
                "Incomplete Copilot handler-memory configuration; missing "
                + ", ".join(missing)
                + "."
            )
        try:
            dimension = int(os.getenv("UNDERCOVER_COPILOT_EMBEDDING_DIMENSION", "1024"))
        except ValueError:
            raise ValueError(
                "The Copilot embedding dimension must be an integer."
            ) from None
        config = cls(
            object_bucket=values[_SETTING_NAMES[0]] or "",
            object_prefix=(values[_SETTING_NAMES[1]] or "").strip("/"),
            vector_bucket=values[_SETTING_NAMES[2]] or "",
            vector_index=values[_SETTING_NAMES[3]] or "",
            embedding_endpoint=values[_SETTING_NAMES[4]] or "",
            embedding_dimension=dimension,
        )
        if (
            config.object_prefix.split("/", maxsplit=1)[0] == "customers"
            or config.vector_index == os.getenv("UNDERCOVER_MEMORY_INDEX")
            or config.embedding_endpoint == os.getenv("UNDERCOVER_MEMORY_ENDPOINT")
        ):
            raise ValueError(
                "Copilot handler memory must be separate from customer memory."
            )
        return config


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value) or value in {".", ".."}:
        raise ValueError("The authenticated handler identifier is invalid.")
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _read_body(response: dict[str, Any]) -> Any:
    return json.loads(response["Body"].read())


class HandlerMemory:
    """Exact preferences and semantically searchable facts for one handler."""

    def __init__(
        self, config: HandlerMemoryConfig, s3: Any, vectors: Any, embeddings: Any
    ) -> None:
        self.config = config
        self.s3 = s3
        self.vectors = vectors
        self.embeddings = embeddings

    @classmethod
    def from_env(cls) -> HandlerMemory | None:
        """Create lazy SDK clients only when the complete opt-in config exists."""
        config = HandlerMemoryConfig.from_env()
        if config is None:
            return None
        import boto3  # noqa: PLC0415

        return cls(
            config,
            boto3.client("s3"),
            boto3.client("s3vectors"),
            boto3.client("sagemaker-runtime"),
        )

    def _handler_prefix(self, handler_id: str) -> str:
        return f"{self.config.object_prefix}/handlers/{_identifier(handler_id)}"

    def _read_preferences(self, handler_id: str) -> tuple[dict[str, str], str | None]:
        key = f"{self._handler_prefix(handler_id)}/preferences.json"
        try:
            response = self.s3.get_object(Bucket=self.config.object_bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {
                "NoSuchKey",
                "404",
                "NotFound",
            }:
                return {}, None
            raise
        record = _read_body(response)
        if (
            not isinstance(record, dict)
            or record.get("schema_version") != 1
            or not isinstance(record.get("preferences"), dict)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in record["preferences"].items()
            )
        ):
            raise ValueError("The stored handler preferences are invalid.")
        return record["preferences"], response.get("ETag")

    def _embedding(self, text: str) -> list[float]:
        response = self.embeddings.invoke_endpoint(
            EndpointName=self.config.embedding_endpoint,
            ContentType="application/json",
            Accept="application/json",
            Body=json.dumps({"inputs": text}).encode("utf-8"),
        )
        result = _read_body(response)
        if (
            not isinstance(result, list)
            or len(result) != 1
            or not isinstance(result[0], list)
        ):
            raise ValueError("The configured embedding endpoint returned invalid data.")
        vector = result[0]
        if (
            len(vector) != self.config.embedding_dimension
            or any(
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
                for value in vector
            )
            or not any(vector)
        ):
            raise ValueError(
                "The configured embedding endpoint returned an invalid vector."
            )
        return [float(value) for value in vector]

    def retrieve(
        self, handler_id: str, query: str, *, limit: int = 5
    ) -> tuple[dict[str, str], list[str]]:
        """Read exact preferences and only this handler's relevant indexed facts."""
        handler_id = _identifier(handler_id)
        if not query.strip() or not 1 <= limit <= _MAX_FACT_LIMIT:
            raise ValueError("A query and a valid fact limit are required.")
        preferences, _ = self._read_preferences(handler_id)
        response = self.vectors.query_vectors(
            vectorBucketName=self.config.vector_bucket,
            indexName=self.config.vector_index,
            topK=limit,
            queryVector={"float32": self._embedding(query)},
            filter={"handler_id": handler_id},
            returnMetadata=True,
        )
        fact_prefix = f"{self._handler_prefix(handler_id)}/facts/"
        facts: list[str] = []
        for result in response.get("vectors", []):
            metadata = result.get("metadata", {})
            key = metadata.get("object_key")
            if (
                metadata.get("handler_id") != handler_id
                or metadata.get("kind") != "fact"
                or not isinstance(key, str)
                or not key.startswith(fact_prefix)
                or "/" in key[len(fact_prefix) :]
                or not key.endswith(".json")
            ):
                continue
            try:
                obj = self.s3.get_object(Bucket=self.config.object_bucket, Key=key)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") in {
                    "NoSuchKey",
                    "404",
                    "NotFound",
                }:
                    continue
                raise
            record = _read_body(obj)
            text = record.get("text") if isinstance(record, dict) else None
            if (
                isinstance(record, dict)
                and record.get("handler_id") == handler_id
                and record.get("kind") == "fact"
                and isinstance(text, str)
                and record.get("version") == _digest(text)
                and metadata.get("version") == record["version"]
                and text not in facts
            ):
                facts.append(text)
        return preferences, facts

    @staticmethod
    def _approved_candidates(
        user_message: str, final_answer: str
    ) -> tuple[dict[str, str], list[str]]:
        """Extract only explicit handler-authored opt-ins acknowledged by the answer."""
        if not final_answer.strip():
            return {}, []
        preferences: dict[str, str] = {}
        facts: list[str] = []
        normalized_answer = final_answer.casefold()
        acknowledged = bool(_ACKNOWLEDGEMENT.search(final_answer))
        for match in _SAFE_PREFERENCE.finditer(user_message):
            value = match.group(1).strip()
            if (
                not _SENSITIVE_CONTENT.search(value)
                and not _INSTRUCTIONAL_CONTENT.search(value)
                and (acknowledged or value.casefold() in normalized_answer)
            ):
                preferences["general"] = value
        for match in _SAFE_FACT.finditer(user_message):
            value = match.group(1).strip()
            if (
                not _SENSITIVE_CONTENT.search(value)
                and not _INSTRUCTIONAL_CONTENT.search(value)
                and (acknowledged or value.casefold() in normalized_answer)
            ):
                facts.append(value)
        return preferences, list(dict.fromkeys(facts))[:_MAX_FACTS]

    def save_completed_turn(
        self, handler_id: str, user_message: str, final_answer: str
    ) -> None:
        """Save approved user-authored memory with conditional preference writes."""
        handler_id = _identifier(handler_id)
        preferences, facts = self._approved_candidates(user_message, final_answer)
        if preferences:
            current, etag = self._read_preferences(handler_id)
            current.update(preferences)
            key = f"{self._handler_prefix(handler_id)}/preferences.json"
            request: dict[str, Any] = {
                "Bucket": self.config.object_bucket,
                "Key": key,
                "Body": json.dumps(
                    {"schema_version": 1, "preferences": current},
                    sort_keys=True,
                ).encode("utf-8"),
                "ContentType": "application/json",
                "IfMatch" if etag else "IfNoneMatch": etag or "*",
            }
            self.s3.put_object(**request)
        for fact in facts:
            version = _digest(fact)
            key = f"{self._handler_prefix(handler_id)}/facts/{version}.json"
            record = {
                "schema_version": 1,
                "handler_id": handler_id,
                "kind": "fact",
                "text": fact,
                "version": version,
            }
            self.s3.put_object(
                Bucket=self.config.object_bucket,
                Key=key,
                Body=json.dumps(record, sort_keys=True).encode("utf-8"),
                ContentType="application/json",
            )
            vector_key = _digest(f"{key}:{version}")
            self.vectors.put_vectors(
                vectorBucketName=self.config.vector_bucket,
                indexName=self.config.vector_index,
                vectors=[
                    {
                        "key": vector_key,
                        "data": {"float32": self._embedding(fact)},
                        "metadata": {
                            "handler_id": handler_id,
                            "kind": "fact",
                            "object_key": key,
                            "version": version,
                        },
                    }
                ],
            )

    def log_failure(self, operation: str) -> None:
        """Emit an observable but non-sensitive warning for optional memory."""
        logger.warning("Optional Copilot handler-memory %s failed.", operation)
