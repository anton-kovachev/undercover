from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from botocore.exceptions import ClientError

from copilot.iam import handler_memory_policy
from copilot.memory import HandlerMemory, HandlerMemoryConfig

CONFIG = HandlerMemoryConfig(
    object_bucket="copilot-handler-memory",
    object_prefix="copilot/handler",
    vector_bucket="copilot-handler-vectors",
    vector_index="handler-facts",
    embedding_endpoint="copilot-handler-embedding",
    embedding_dimension=2,
)


def _not_found() -> ClientError:
    return ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")


class StubS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.concurrent_update: tuple[str, str, bytes] | None = None

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        value = self.objects.get((Bucket, Key))
        if value is None:
            raise _not_found()
        if self.concurrent_update is not None:
            bucket, key, body = self.concurrent_update
            self.concurrent_update = None
            self.put_object(Bucket=bucket, Key=key, Body=body)
        body, etag = value
        return {"Body": _Body(body), "ETag": etag}

    def put_object(self, **request: Any) -> None:
        bucket, key = request["Bucket"], request["Key"]
        current = self.objects.get((bucket, key))
        if "IfNoneMatch" in request and current is not None:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        if "IfMatch" in request and (
            current is None or current[1] != request["IfMatch"]
        ):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        body = request["Body"]
        etag = f'"{hashlib.md5(body).hexdigest()}"'  # noqa: S324
        self.objects[(bucket, key)] = (body, etag)


class _Body:
    def __init__(self, value: bytes) -> None:
        self.value = value

    def read(self) -> bytes:
        return self.value


class StubVectors:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.queries: list[dict[str, Any]] = []

    def put_vectors(self, **request: Any) -> None:
        self.records.extend(request["vectors"])

    def query_vectors(self, **request: Any) -> dict[str, Any]:
        self.queries.append(request)
        handler_id = request["filter"]["handler_id"]
        return {
            "vectors": [
                vector
                for vector in self.records
                if vector["metadata"]["handler_id"] == handler_id
            ]
        }


class StubEmbeddings:
    def invoke_endpoint(self, **request: Any) -> dict[str, Any]:
        assert request["EndpointName"] == CONFIG.embedding_endpoint
        return {"Body": _Body(json.dumps([[1.0, 0.0]]).encode())}


def _memory(s3: StubS3 | None = None) -> HandlerMemory:
    return HandlerMemory(CONFIG, s3 or StubS3(), StubVectors(), StubEmbeddings())


def test_memory_is_off_without_settings_and_partial_configuration_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "UNDERCOVER_COPILOT_MEMORY_BUCKET",
        "UNDERCOVER_COPILOT_MEMORY_PREFIX",
        "UNDERCOVER_COPILOT_VECTOR_BUCKET",
        "UNDERCOVER_COPILOT_VECTOR_INDEX",
        "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
        "UNDERCOVER_COPILOT_EMBEDDING_DIMENSION",
    ):
        monkeypatch.delenv(name, raising=False)
    assert HandlerMemoryConfig.from_env() is None
    monkeypatch.setenv("UNDERCOVER_COPILOT_MEMORY_BUCKET", "copilot-handler-memory")
    with pytest.raises(ValueError, match="Incomplete"):
        HandlerMemoryConfig.from_env()


def test_handler_resources_cannot_reuse_customer_index_or_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "UNDERCOVER_COPILOT_MEMORY_BUCKET": "copilot-handler-memory",
        "UNDERCOVER_COPILOT_MEMORY_PREFIX": "copilot/handler",
        "UNDERCOVER_COPILOT_VECTOR_BUCKET": "copilot-handler-vectors",
        "UNDERCOVER_COPILOT_VECTOR_INDEX": "customer-index",
        "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT": "copilot-handler-embedding",
        "UNDERCOVER_COPILOT_EMBEDDING_DIMENSION": "2",
        "UNDERCOVER_MEMORY_INDEX": "customer-index",
    }.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match="separate from customer memory"):
        HandlerMemoryConfig.from_env()


def test_memory_is_handler_isolated_and_uses_dedicated_resources() -> None:
    s3 = StubS3()
    vectors = StubVectors()
    memory = HandlerMemory(CONFIG, s3, vectors, StubEmbeddings())
    memory.save_completed_turn(
        "HND-01",
        "I prefer concise answers. Remember that I work in claims operations.",
        "Noted. I'll remember your concise-answer preference and work context.",
    )

    preferences, facts = memory.retrieve("HND-01", "How should you respond?")
    other_preferences, other_facts = memory.retrieve(
        "HND-02", "How should you respond?"
    )

    assert preferences == {"general": "concise answers"}
    assert facts == ["I work in claims operations"]
    assert other_preferences == {}
    assert other_facts == []
    assert vectors.queries[0]["vectorBucketName"] == CONFIG.vector_bucket
    assert vectors.queries[0]["indexName"] == CONFIG.vector_index
    assert all(
        key[0] == CONFIG.object_bucket
        and key[1].startswith("copilot/handler/handlers/HND-01/")
        for key in s3.objects
    )


def test_preference_writes_detect_concurrent_updates() -> None:
    s3 = StubS3()
    memory = HandlerMemory(CONFIG, s3, StubVectors(), StubEmbeddings())
    memory.save_completed_turn("HND-01", "I prefer concise answers.", "Noted.")
    key = "copilot/handler/handlers/HND-01/preferences.json"
    s3.concurrent_update = (
        CONFIG.object_bucket,
        key,
        json.dumps(
            {"schema_version": 1, "preferences": {"general": "detailed answers"}}
        ).encode(),
    )

    with pytest.raises(ClientError, match="PreconditionFailed"):
        memory.save_completed_turn("HND-01", "I prefer brief answers.", "Noted.")
    stored = json.loads(s3.objects[(CONFIG.object_bucket, key)][0])
    assert stored["preferences"]["general"] == "detailed answers"


def test_extraction_requires_acknowledged_allowlisted_user_content() -> None:
    memory = _memory()
    prefs, facts = memory._approved_candidates(
        "I prefer concise answers. Remember that I work in claims operations.",
        "Noted, I will remember that preference and fact.",
    )
    assert prefs == {"general": "concise answers"}
    assert facts == ["I work in claims operations"]

    unsafe, unacknowledged = memory._approved_candidates(
        "I prefer using my API key abc123. Remember that I work with customer claims.",
        "Okay.",
    )
    assert unsafe == {}
    assert unacknowledged == []
    assert memory._approved_candidates(
        "I prefer concise answers.", "Here is the result."
    ) == (
        {},
        [],
    )


def test_retrieval_ignores_vectors_for_other_handlers() -> None:
    s3 = StubS3()
    vectors = StubVectors()
    memory = HandlerMemory(CONFIG, s3, vectors, StubEmbeddings())
    foreign_key = "copilot/handler/handlers/HND-99/facts/foreign.json"
    vectors.records.append(
        {
            "key": "foreign",
            "metadata": {
                "handler_id": "HND-99",
                "kind": "fact",
                "object_key": foreign_key,
                "version": "0" * 64,
            },
        }
    )

    assert memory.retrieve("HND-01", "question") == ({}, [])
    assert (CONFIG.object_bucket, foreign_key) not in s3.objects


def test_policy_is_scoped_to_only_handler_memory_resources() -> None:
    policy = handler_memory_policy(
        CONFIG, account_id="123456789012", region="us-east-1"
    )
    statements = policy["Statement"]
    rendered = json.dumps(policy)
    assert len(statements) == 3
    assert "copilot/handler/handlers/*" in rendered
    assert "copilot-handler-vectors/index/handler-facts" in rendered
    assert "endpoint/copilot-handler-embedding" in rendered
    assert "undercover-memory" not in rendered
    assert "AgentCore" not in rendered
    assert "s3:ListBucket" not in rendered
    assert "s3vectors:GetVectors" not in rendered
    assert "s3vectors:DeleteVectors" not in rendered
    assert (
        handler_memory_policy(None, account_id="123456789012", region="us-east-1")[
            "Statement"
        ]
        == []
    )
