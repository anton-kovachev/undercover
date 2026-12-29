import hashlib
import io
import json

import pytest
from botocore.exceptions import ClientError
from botocore.session import get_session
from botocore.validate import validate_parameters

from labs.week3_memory import MemoryConfig, Week3Memory


def validate_request(service: str, operation: str, request: dict) -> None:
    model = get_session().get_service_model(service)
    validate_parameters(request, model.operation_model(operation).input_shape)


def error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class Objects:
    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}

    def put_object(self, **request):
        validate_request("s3", "PutObject", request)
        key, body = request["Key"], request["Body"]
        current = self.items.get(key)
        etag = (
            hashlib.md5(current, usedforsecurity=False).hexdigest()
            if current is not None
            else None
        )
        if request.get("IfNoneMatch") == "*" and current is not None:
            raise error("PreconditionFailed", "PutObject")
        if "IfMatch" in request and request["IfMatch"] != etag:
            raise error("PreconditionFailed", "PutObject")
        self.items[key] = body

    def get_object(self, **request):
        validate_request("s3", "GetObject", request)
        try:
            body = self.items[request["Key"]]
        except KeyError:
            raise error("NoSuchKey", "GetObject") from None
        return {
            "Body": io.BytesIO(body),
            "ETag": hashlib.md5(body, usedforsecurity=False).hexdigest(),
        }


class Vectors:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.fail_put = False

    def put_vectors(self, **request):
        validate_request("s3vectors", "PutVectors", request)
        if self.fail_put:
            raise error("AccessDeniedException", "PutVectors")
        for vector in request["vectors"]:
            self.items[vector["key"]] = vector

    def query_vectors(self, **request):
        validate_request("s3vectors", "QueryVectors", request)
        conditions = request["filter"]["$and"]
        actor_type, actor_id = conditions[0]["actor_type"], conditions[1]["actor_id"]
        matches = [
            item
            for item in self.items.values()
            if item["metadata"]["actor_type"] == actor_type
            and item["metadata"]["actor_id"] == actor_id
        ]
        start = int(request.get("nextToken", "0"))
        page = matches[start : start + 1]
        return {
            "vectors": page,
            **({"nextToken": str(start + 1)} if start + 1 < len(matches) else {}),
        }


class Embeddings:
    def __init__(self) -> None:
        self.value = [[0.5, 0.5]]
        self.calls = 0

    def invoke_endpoint(self, **request):
        validate_request("sagemaker-runtime", "InvokeEndpoint", request)
        self.calls += 1
        assert json.loads(request["Body"])["inputs"]
        return {"Body": io.BytesIO(json.dumps(self.value).encode())}


@pytest.fixture
def memory():
    return Week3Memory(
        MemoryConfig("objects", "vectors", "customers", "handlers", "embedding", 2),
        Objects(),
        Vectors(),
        Embeddings(),
    )


def test_scoped_search_excludes_current_claim_and_paginates(memory):
    memory.save("customer", "CUS-1", "claim", "CLM-1", "first claim")
    memory.save("customer", "CUS-1", "claim", "CLM-2", "current claim")
    memory.save("customer", "CUS-1", "fact", "F-1", "customer fact")
    memory.save("customer", "CUS-2", "fact", "F-1", "other customer")
    memory.save("handler", "CUS-1", "fact", "F-1", "handler fact")
    calls = memory.runtime.calls

    assert memory.search(
        "customer", "CUS-1", "earlier claims", exclude_claim="CLM-2"
    ) == ["first claim", "customer fact"]
    assert memory.runtime.calls == calls + 1
    assert memory.search("customer", "CUS-3", "earlier claims") == []


def test_repeated_and_changed_memory_ignores_stale_vectors(memory):
    memory.save("customer", "CUS-1", "claim", "CLM-1", "old")
    memory.save("customer", "CUS-1", "claim", "CLM-1", "old")
    assert len(memory.vectors.items) == 1
    memory.save("customer", "CUS-1", "claim", "CLM-1", "new")
    fresh_instance = Week3Memory(
        memory.config, memory.s3, memory.vectors, memory.runtime
    )
    assert fresh_instance.search("customer", "CUS-1", "claim") == ["new"]


def test_failed_index_write_can_be_retried_without_repeating_the_claim(memory):
    memory.vectors.fail_put = True
    with pytest.raises(ClientError, match="AccessDeniedException"):
        memory.save("customer", "CUS-1", "claim", "CLM-1", "decided claim")
    memory.vectors.fail_put = False
    memory.reindex("customer", "CUS-1", "claim", "CLM-1")
    assert memory.search("customer", "CUS-1", "claim") == ["decided claim"]


def test_preferences_use_exact_keys_and_conditional_writes(memory):
    assert memory.get_preferences("HND-1") is None
    memory.put_preferences("HND-1", {"format": "short bullets"}, None)
    first, etag = memory.get_preferences("HND-1")
    assert first == {"format": "short bullets"}
    assert memory.get_preferences("HND-2") is None
    memory.put_preferences("HND-1", {"format": "amounts first"}, etag)
    with pytest.raises(ClientError, match="PreconditionFailed"):
        memory.put_preferences("HND-1", {"format": "stale edit"}, etag)
    assert memory.get_preferences("HND-1")[0] == {"format": "amounts first"}


@pytest.mark.parametrize("value", [[[0.1]], [[float("nan"), 1]], [[0, 0]], [0.1, 0.2]])
def test_invalid_embedding_is_an_error(memory, value):
    memory.runtime.value = value
    with pytest.raises(ValueError, match="embedding"):
        memory.search("customer", "CUS-1", "claim")


def test_invalid_scope_and_unexpected_query_result_fail_closed(memory):
    with pytest.raises(ValueError, match="identifiers"):
        memory.search("customer", "../CUS-1", "claim")
    memory.vectors.query_vectors = lambda **_: {
        "vectors": [{"metadata": {"actor_type": "customer", "actor_id": "CUS-2"}}]
    }
    with pytest.raises(ValueError, match="different actor"):
        memory.search("customer", "CUS-1", "claim")


def test_access_denied_is_not_treated_as_missing_preferences(memory):
    def denied(**_request):
        raise error("AccessDenied", "GetObject")

    memory.s3.get_object = denied
    with pytest.raises(ClientError, match="AccessDenied"):
        memory.get_preferences("HND-1")


def test_reindex_rejects_a_corrupt_source_record(memory):
    memory.save("customer", "CUS-1", "claim", "CLM-1", "claim")
    key = "customers/CUS-1/claim/CLM-1.json"
    record = json.loads(memory.s3.items[key])
    record["text"] = None
    memory.s3.items[key] = json.dumps(record).encode()
    with pytest.raises(ValueError, match="identity or version"):
        memory.reindex("customer", "CUS-1", "claim", "CLM-1")
