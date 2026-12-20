import io
import json
from pathlib import Path
from typing import Any

import nbformat
import pytest
from botocore.exceptions import ClientError

from agent.memory import MemoryConfig
from labs import week3day3_memory as lab

NOTEBOOK = Path(__file__).parents[1] / "week3day3.ipynb"
CONFIG = MemoryConfig("objects", "vectors", lab.INDEX, lab.ENDPOINT, lab.DIMENSION)


def missing(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "NotFoundException"}}, operation)


class Clients:
    """Records calls and remembers which resources exist."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.have = set(existing or ())
        self.objects: dict[str, bytes] = {}
        self.vector_keys = ["a", "b"]

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        def call(**request: Any) -> dict[str, Any]:  # noqa: ANN401
            self.calls.append(name)
            return self.respond(name, request)

        return call

    def respond(self, name: str, request: dict[str, Any]) -> dict[str, Any]:
        kinds = {
            "head_bucket": "bucket",
            "get_vector_bucket": "vector_bucket",
            "get_index": "index",
            "describe_endpoint": "endpoint",
        }
        if name in kinds and kinds[name] not in self.have:
            raise missing(name)
        if name == "get_index":
            return {"index": {"dimension": 384, "distanceMetric": "cosine", "indexName": "i"}}
        if name == "create_bucket":
            self.have.add("bucket")
        if name == "create_vector_bucket":
            self.have.add("vector_bucket")
        if name == "create_index":
            self.have.add("index")
        if name == "create_endpoint":
            self.have.add("endpoint")
        if name == "delete_endpoint":
            self.have.discard("endpoint")
        if name == "get_object":
            return {"Body": io.BytesIO(self.objects[request["Key"]])}
        return {}

    def get_paginator(self, name: str) -> Any:  # noqa: ANN401
        owner = self

        class Pages:
            def paginate(self, **_: Any) -> list[dict[str, Any]]:  # noqa: ANN401
                owner.calls.append(name)
                if name == "list_vectors":
                    return [{"vectors": [{"key": key} for key in owner.vector_keys]}]
                return [{"Contents": [{"Key": "customers/x"}]}]

        return Pages()

    def get_waiter(self, _: str) -> Any:  # noqa: ANN401
        class Waiter:
            def wait(self, **__: Any) -> None:  # noqa: ANN401
                pass

        return Waiter()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(lab, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(lab, "save_state", lambda s, path=tmp_path / "state.json": path.write_text(json.dumps(s)))
    return {"created": [], "env": {}}


def test_setup_creates_then_reuses_and_teardown_deletes_only_what_it_made(state):
    clients = Clients()
    both = {"s3": clients, "s3vectors": clients, "sagemaker": clients}
    lab.provision_storage(both, CONFIG, "eu-west-1", state)
    lab.provision_endpoint(clients, state, "role", "image", "rev")
    assert state["created"] == ["bucket", "vector_bucket", "index", "model", "endpoint_config", "endpoint"]
    clients.calls.clear()
    lab.provision_storage(both, CONFIG, "eu-west-1", state)
    assert lab.provision_endpoint(clients, state) == "existing"
    assert not [call for call in clients.calls if call.startswith("create")]
    deleted = lab.teardown(both, CONFIG, state, wait=False)
    assert deleted == ["endpoint", "endpoint_config", "model", "index", "vector_bucket", "bucket"]
    assert state["created"] == []


def test_teardown_leaves_borrowed_resources(state):
    clients = Clients({"bucket", "vector_bucket", "index", "endpoint"})
    both = {"s3": clients, "s3vectors": clients, "sagemaker": clients}
    lab.provision_storage(both, CONFIG, "us-east-1", state)
    assert lab.teardown(both, CONFIG, state, wait=False) == []
    assert not [call for call in clients.calls if call.startswith("delete")]


def test_endpoint_needs_approved_inputs(state):
    with pytest.raises(RuntimeError, match="approved"):
        lab.provision_endpoint(Clients(), state)


def test_env_is_restored(state, tmp_path):
    env = tmp_path / ".env"
    env.write_text("UNDERCOVER_MEMORY_INDEX=mine\n")
    values: dict[str, str | None] = {}

    def set_key(_: Path, name: str, value: str, **__: Any) -> None:  # noqa: ANN401
        values[name] = value

    def unset_key(_: Path, name: str) -> None:
        values.pop(name, None)

    lab.point_agent_at_memory(CONFIG, env, state, set_key)
    assert values["UNDERCOVER_MEMORY_INDEX"] == lab.INDEX
    lab.restore_env(env, state, set_key, unset_key)
    assert values == {"UNDERCOVER_MEMORY_INDEX": "mine"}


def test_show_saved_reads_the_object():
    clients = Clients()
    clients.objects["customers/CUS-1/claim/CLM-1.json"] = b'{"text": "hello"}'
    assert lab.show_saved(clients, CONFIG, "CUS-1", "CLM-1")["text"] == "hello"


def test_notebook_is_valid_and_has_no_agentcore_memory_calls():
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    nbformat.validate(notebook)
    text = "\n".join(cell.source for cell in notebook.cells)
    for old in (
        "create_memory",
        "list_memory_records",
        "retrieve_memory_records",
        "delete_memory(",
        "UNDERCOVER_MEMORY_ID",
        "session.client(\"bedrock-agentcore\")",
    ):
        assert old not in text
    for new in ("CustomerMemory", "provision_storage", "teardown", "show_saved"):
        assert new in text
