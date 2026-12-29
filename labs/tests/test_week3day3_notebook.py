import io
import json
import os
import runpy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import nbformat
import pytest
import boto3
import dotenv
from botocore.exceptions import ClientError

from agent.memory import MemoryConfig
from labs import week3day3_memory as lab

NOTEBOOK = Path(__file__).parents[1] / "week3day3.ipynb"
CONFIG = MemoryConfig("objects", "vectors", lab.INDEX, lab.ENDPOINT, lab.DIMENSION)


@pytest.mark.parametrize(
    "name",
    [
        "week3day2_lab2.ipynb",
        "week3day3.ipynb",
        "week3day4_lab1.ipynb",
        "week3day4_lab2.ipynb",
        "week3day5_lab1.ipynb",
        "week3day5_lab2.ipynb",
    ],
)
@pytest.mark.parametrize("configured", [None, "eu-west-1"])
def test_aws_notebook_sessions_use_the_configured_region(
    name: str, configured: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if configured is None:
        monkeypatch.delenv("AWS_REGION", raising=False)
    else:
        monkeypatch.setenv("AWS_REGION", configured)
    expected = configured or "eu-north-1"
    session = Mock(region_name=expected)
    session.client.return_value.get_caller_identity.return_value = {
        "Account": "123456789012",
        "Arn": "arn:aws:iam::123456789012:user/test",
    }
    boto = Mock()
    boto.Session.return_value = session
    notebook = nbformat.read(NOTEBOOK.with_name(name), as_version=4)
    cell = next(cell for cell in notebook.cells if "session = boto3.Session(" in cell.source)
    scope = {
        "boto3": boto,
        "os": os,
        "load_dotenv": Mock(),
        "dotenv_values": Mock(return_value={}),
    }
    exec(compile(cell.source, name, "exec"), scope)  # noqa: S102
    boto.Session.assert_called_once_with(region_name=expected)


def test_teardown_notebook_uses_region_from_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    session = Mock(region_name="eu-west-1")
    session.client.return_value.get_caller_identity.return_value = {
        "Account": "123456789012",
        "Arn": "arn:aws:iam::123456789012:user/test",
    }
    boto = Mock()
    boto.Session.return_value = session
    notebook = nbformat.read(NOTEBOOK.with_name("week3day5_lab2.ipynb"), as_version=4)
    cell = next(cell for cell in notebook.cells if "session = boto3.Session(" in cell.source)
    scope = {
        "boto3": boto,
        "os": os,
        "dotenv_values": Mock(return_value={"AWS_REGION": "eu-west-1"}),
    }
    exec(compile(cell.source, "week3day5_lab2.ipynb", "exec"), scope)  # noqa: S102
    boto.Session.assert_called_once_with(region_name="eu-west-1")


@pytest.mark.parametrize("configured", [None, "eu-west-1"])
def test_week3_aws_helper_uses_the_configured_region(
    configured: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if configured is None:
        monkeypatch.delenv("AWS_REGION", raising=False)
    else:
        monkeypatch.setenv("AWS_REGION", configured)
    expected = configured or "eu-north-1"
    session = Mock(region_name=expected)
    session.client.return_value.get_caller_identity.return_value = {
        "Account": "123456789012"
    }
    constructor = Mock(return_value=session)
    monkeypatch.setattr(boto3, "Session", constructor)
    monkeypatch.setattr(dotenv, "load_dotenv", Mock())
    runpy.run_path(str(NOTEBOOK.with_name("week3day4_aws.py")))
    constructor.assert_called_once_with(region_name=expected)


@pytest.mark.parametrize("memory_enabled", [False, True])
def test_runtime_lab_forwards_configured_agent_settings(
    memory_enabled: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    memory = {
        "UNDERCOVER_MEMORY_BUCKET": "objects",
        "UNDERCOVER_MEMORY_VECTOR_BUCKET": "vectors",
        "UNDERCOVER_MEMORY_INDEX": "summaries",
        "UNDERCOVER_MEMORY_ENDPOINT": "endpoint",
        "UNDERCOVER_MEMORY_DIMENSION": "384",
    }
    for name in (*memory, "UNDERCOVER_ITEM_MEMORY_INDEX", "MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-model-key")
    if memory_enabled:
        for name, value in memory.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("UNDERCOVER_ITEM_MEMORY_INDEX", "items")
    notebook = nbformat.read(NOTEBOOK.with_name("week3day4_lab2.ipynb"), as_version=4)
    cell = next(cell for cell in notebook.cells if "AGENTCORE_CREDENTIAL_DATABASE_URL" in cell.source)
    set_key = Mock()
    scope = {
        "Path": Mock(return_value=Mock()),
        "os": os,
        "API_KEY": "secret-api-key",
        "POOLED_DATABASE_URL": "secret-database-url",
        "app_url": "https://app.example",
        "gateway_url": "https://gateway.example",
        "region": "eu-north-1",
        "set_key": set_key,
    }
    exec(compile(cell.source, "week3day4_lab2.ipynb", "exec"), scope)  # noqa: S102
    settings = scope["settings"]
    assert settings["BACKEND_URL"] == "https://app.example"
    assert settings["AWS_REGION"] == "eu-north-1"
    assert settings["UNDERCOVER_MEMORY_BUCKET"] == ("objects" if memory_enabled else "")
    assert settings["UNDERCOVER_ITEM_MEMORY_INDEX"] == ("items" if memory_enabled else "")
    assert "secret-" not in capsys.readouterr().out
    cdk = (NOTEBOOK.parents[1] / "agentcore/cdk/lib/cdk-stack.ts").read_text()
    assert all(f"'{name}'" in cdk or f'"{name}"' in cdk for name in settings)


@pytest.mark.parametrize("item_index", ["", "same"])
def test_runtime_lab_rejects_incomplete_or_conflicting_memory(
    item_index: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "UNDERCOVER_MEMORY_BUCKET", "UNDERCOVER_MEMORY_VECTOR_BUCKET",
        "UNDERCOVER_MEMORY_INDEX", "UNDERCOVER_MEMORY_ENDPOINT",
        "UNDERCOVER_MEMORY_DIMENSION", "UNDERCOVER_ITEM_MEMORY_INDEX",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")
    if item_index:
        for name, value in {
            "UNDERCOVER_MEMORY_VECTOR_BUCKET": "vectors",
            "UNDERCOVER_MEMORY_INDEX": "same",
            "UNDERCOVER_MEMORY_ENDPOINT": "endpoint",
            "UNDERCOVER_MEMORY_DIMENSION": "384",
            "UNDERCOVER_ITEM_MEMORY_INDEX": "same",
        }.items():
            monkeypatch.setenv(name, value)
    notebook = nbformat.read(NOTEBOOK.with_name("week3day4_lab2.ipynb"), as_version=4)
    cell = next(cell for cell in notebook.cells if "AGENTCORE_CREDENTIAL_DATABASE_URL" in cell.source)
    set_key = Mock()
    scope = {
        "Path": Mock(return_value=Mock()), "os": os, "API_KEY": "secret",
        "POOLED_DATABASE_URL": "secret", "app_url": "https://app.example",
        "gateway_url": "https://gateway.example", "region": "eu-north-1",
        "set_key": set_key,
    }
    with pytest.raises(ValueError, match="memory|MEMORY"):
        exec(compile(cell.source, "week3day4_lab2.ipynb", "exec"), scope)  # noqa: S102
    set_key.assert_not_called()


def missing(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "NotFoundException"}}, operation)


class Clients:
    """Records calls and remembers which resources exist."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.requests: dict[str, dict[str, Any]] = {}
        self.have = set(existing or ())
        self.objects: dict[str, bytes] = {}
        self.vector_keys = ["a", "b"]

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        def call(**request: Any) -> dict[str, Any]:  # noqa: ANN401
            self.calls.append(name)
            self.requests[name] = request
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
        if name in {"create_role", "get_role"}:
            return {"Role": {"Arn": "arn:aws:iam::123456789012:role/test"}}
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


def test_state_helpers_follow_the_selected_state_file(tmp_path, monkeypatch):
    state_file = tmp_path / "copilot-state.json"
    monkeypatch.setattr(lab, "STATE_FILE", state_file)
    state = {"created": ["bucket"], "env": {}}

    lab.save_state(state)

    assert lab.load_state() == state


def test_setup_creates_then_reuses_and_teardown_deletes_only_what_it_made(state):
    clients = Clients()
    both = {"s3": clients, "s3vectors": clients, "sagemaker": clients}
    lab.provision_storage(both, CONFIG, "eu-west-1", state)
    lab.provision_endpoint(
        clients, state, lab.EndpointBuild("role", "image", "rev")
    )
    assert state["created"] == [
        "bucket",
        "vector_bucket",
        "index",
        "model",
        "endpoint_config",
        "endpoint",
    ]
    clients.calls.clear()
    lab.provision_storage(both, CONFIG, "eu-west-1", state)
    assert lab.provision_endpoint(clients, state) == "existing"
    assert not [call for call in clients.calls if call.startswith("create")]
    deleted = lab.teardown(both, CONFIG, state, wait=False)
    assert deleted == [
        "endpoint",
        "endpoint_config",
        "model",
        "index",
        "vector_bucket",
        "bucket",
    ]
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


def test_lab_endpoint_creates_role_and_pooled_model_then_tears_down(state, monkeypatch):
    clients = Clients()
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    aws = {"sagemaker": clients, "iam": clients}
    assert lab.provision_lab_endpoint(aws, state, "us-east-1") == "created"
    assert state["created"] == ["role", "model", "endpoint_config", "endpoint"]
    model = clients.requests["create_model"]
    assert model["PrimaryContainer"]["Image"].startswith(
        "683313688378.dkr.ecr.us-east-1.amazonaws.com/tei-cpu:"
    )
    assert model["PrimaryContainer"]["Environment"] == {
        "HF_MODEL_ID": lab.MODEL_ID,
        "REVISION": lab.MODEL_REVISION,
    }
    trust = json.loads(clients.requests["create_role"]["AssumeRolePolicyDocument"])
    assert trust["Statement"][0]["Principal"] == {"Service": "sagemaker.amazonaws.com"}
    both = {"s3": clients, "s3vectors": clients, "sagemaker": clients, "iam": clients}
    assert lab.teardown(both, CONFIG, state, wait=False) == [
        "endpoint", "endpoint_config", "model", "role"
    ]
    assert clients.calls.index("delete_model") < clients.calls.index("delete_role")


def test_copilot_lab_endpoint_uses_isolated_names_and_tears_down(state, monkeypatch):
    clients = Clients()
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    aws = {"sagemaker": clients, "iam": clients}
    resources = lab.COPILOT_ENDPOINTS

    assert (
        lab.provision_copilot_lab_endpoint(aws, state, "eu-north-1")
        == "created"
    )
    assert clients.requests["create_role"]["RoleName"] == resources.role
    assert clients.requests["create_model"]["ModelName"] == resources.model
    assert (
        clients.requests["create_endpoint_config"]["EndpointConfigName"]
        == resources.config
    )
    assert clients.requests["create_endpoint"]["EndpointName"] == resources.endpoint

    both = {"s3": clients, "s3vectors": clients, "sagemaker": clients, "iam": clients}
    assert lab.teardown(
        both, CONFIG, state, wait=False, endpoint_resources=resources
    ) == ["endpoint", "endpoint_config", "model", "role"]
    assert clients.requests["delete_endpoint"]["EndpointName"] == resources.endpoint
    assert (
        clients.requests["delete_endpoint_config"]["EndpointConfigName"]
        == resources.config
    )
    assert clients.requests["delete_model"]["ModelName"] == resources.model


def test_lab_endpoint_reuses_existing_without_creating_role(state):
    clients = Clients({"endpoint"})
    aws = {"sagemaker": clients, "iam": clients}
    assert lab.provision_lab_endpoint(aws, state, "us-east-1") == "existing"
    assert "create_role" not in clients.calls
    assert state["created"] == []


def test_lab_endpoint_rejects_unknown_region_before_creating_role(state):
    clients = Clients()
    with pytest.raises(ValueError, match="TEI_IMAGE_URI"):
        lab.provision_lab_endpoint(
            {"sagemaker": clients, "iam": clients}, state, "unknown-region"
        )
    assert "create_role" not in clients.calls


def test_lab_endpoint_resumes_after_partial_creation(state, monkeypatch):
    clients = Clients()
    state["created"] = ["role", "model", "endpoint_config"]
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    aws = {"sagemaker": clients, "iam": clients}
    assert lab.provision_lab_endpoint(aws, state, "us-east-1") == "created"
    assert "get_role" in clients.calls
    assert "create_role" not in clients.calls
    assert "create_model" not in clients.calls
    assert "create_endpoint_config" not in clients.calls


def test_teardown_can_resume_after_role_failure(state):
    class FailingRole(Clients):
        def delete_role(self, **_: Any) -> None:  # noqa: ANN401
            raise RuntimeError("role deletion failed")

    clients = FailingRole({"endpoint"})
    state["created"] = ["role", "model", "endpoint_config", "endpoint"]
    aws = {"s3": clients, "s3vectors": clients, "sagemaker": clients, "iam": clients}
    with pytest.raises(RuntimeError, match="role deletion failed"):
        lab.teardown(aws, CONFIG, state, wait=False)
    assert state["created"] == ["role"]
    aws["iam"] = Clients()
    assert lab.teardown(aws, CONFIG, state, wait=False) == ["role"]


def test_endpoint_cell_is_valid_python():
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    cell = next(
        cell for cell in notebook.cells if "provision_lab_endpoint" in cell.source
    )
    compile(cell.source, str(NOTEBOOK), "exec")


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


def test_show_saved_uses_current_verified_memory_when_available():
    memory = Mock()
    memory.read_current.return_value = {"text": "current"}
    result = lab.show_saved(Mock(), CONFIG, "CUS-1", "CLM-1", memory=memory)
    assert result == {"text": "current"}
    memory.read_current.assert_called_once_with("CUS-1", "CLM-1")


def test_notebook_memory_search_uses_the_app_publication_authority():
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    cell = next(cell for cell in notebook.cells if "memory = CustomerMemory(" in cell.source)
    lab_memory = Mock()
    lab_memory.names.return_value = ("objects", "vectors")
    lab_memory.load_state.return_value = {"created": []}
    memory_config = Mock()
    backend_api = Mock()
    http = Mock()
    client = http.Client.return_value
    scope = {
        "account": "123456789012",
        "region": "eu-north-1",
        "app_url": "https://app.example",
        "lab_memory": lab_memory,
        "MemoryConfig": Mock(return_value=memory_config),
        "BackendApi": backend_api,
        "CustomerMemory": Mock(),
        "httpx": http,
        "s3": Mock(),
        "s3vectors": Mock(),
        "sagemaker_runtime": Mock(),
    }
    exec(compile(cell.source, "week3day3.ipynb", "exec"), scope)  # noqa: S102
    http.Client.assert_called_once_with(base_url="https://app.example", timeout=60)
    backend_api.assert_called_once_with(client)
    assert scope["CustomerMemory"].call_args.args[-1] is backend_api.return_value


def test_notebook_environment_cell_does_not_print_credentials(monkeypatch, capsys):
    monkeypatch.setenv("UNDERCOVER_API_KEY", "secret-model-key")
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    cell = next(cell for cell in notebook.cells if cell.get("id") == "67d5e1eb")
    exec(compile(cell.source, "week3day3.ipynb", "exec"), {"os": os})  # noqa: S102
    assert "secret-model-key" not in capsys.readouterr().out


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


def test_day5_deployment_forwards_current_supabase_environment() -> None:
    notebook = nbformat.read(NOTEBOOK.with_name("week3day5_lab1.ipynb"), as_version=4)
    cell = next(cell for cell in notebook.cells if "app_environment = {" in cell.source)
    deploy = Mock(return_value="https://app.example")
    scope = {
        "POOLED_DATABASE_URL": "postgresql://pooler:secret@db.example:6543/postgres",
        "SUPABASE_URL": "https://project.supabase.co",
        "NEXT_PUBLIC_SUPABASE_URL": "https://project.supabase.co",
        "SUPABASE_PUBLISHABLE_KEY": "public-key",
        "API_KEY": "agent-key",
        "aws": Mock(deploy_app=deploy),
    }

    exec(compile(cell.source, "week3day5_lab1.ipynb", "exec"), scope)  # noqa: S102

    environment = deploy.call_args.args[0]
    assert environment["SUPABASE_URL"] == "https://project.supabase.co"
    assert environment["NEXT_PUBLIC_SUPABASE_URL"] == "https://project.supabase.co"
    assert environment["NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY"] == "public-key"


def test_day5_notebooks_use_s3_handler_memory_without_legacy_memory_apis() -> None:
    for name in ("week3day5_lab1.ipynb", "week3day5_lab2.ipynb"):
        notebook = nbformat.read(NOTEBOOK.with_name(name), as_version=4)
        nbformat.validate(notebook)
        text = "\n".join(cell.source for cell in notebook.cells)
        assert "VITE_SUPABASE_URL" not in text
        assert "create_memory(" not in text
        assert "list_memory_records(" not in text
        assert "UNDERCOVER_COPILOT_MEMORY_ID" not in text
    lab1 = "\n".join(
        cell.source
        for cell in nbformat.read(
            NOTEBOOK.with_name("week3day5_lab1.ipynb"), as_version=4
        ).cells
    )
    lab2 = "\n".join(
        cell.source
        for cell in nbformat.read(
            NOTEBOOK.with_name("week3day5_lab2.ipynb"), as_version=4
        ).cells
    )
    assert "UNDERCOVER_COPILOT_VECTOR_INDEX" in lab1
    assert "provision_copilot_lab_endpoint" in lab1
    assert "HandlerMemory" in lab1
    assert "CUSTOMER_STATE_FILE" in lab2
    assert "COPILOT_STATE_FILE" in lab2
