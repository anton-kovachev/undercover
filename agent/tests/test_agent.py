from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from agent import main
from agent.api import BackendApi, BackendError
from agent.main import ReasoningChatOpenAI
from agent.middleware import StepLoggingMiddleware
from agent.tests.helpers import start_direct_claim
from agent.tools import evaluate, payout_benefit, payout_lines


class StubModel(GenericFakeChatModel):
    """A chat model that gives scripted replies in place of a real model."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "StubModel":  # noqa: ANN401, ARG002
        return self


def call(name: str, **args: Any) -> AIMessage:  # noqa: ANN401
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"{name}-1"}]
    )


def stub(*replies: AIMessage) -> StubModel:
    return StubModel(messages=iter(replies))


def decide(claim_id: str, decision: str, payout: float) -> AIMessage:
    return call(
        "submit_decision",
        claim_id=claim_id,
        decision=decision,
        payout=payout,
        reason="Covered by the wording.",
        policy_section="Section 1",
    )


def http(client: TestClient) -> httpx.Client:
    return cast("httpx.Client", client)


def claim(client: TestClient, claim_id: str) -> dict[str, Any]:
    return client.get(f"/api/claims/{claim_id}").json()


def kinds(client: TestClient, claim_id: str) -> list[str]:
    return [event["kind"] for event in claim(client, claim_id)["events"]]


def test_approves_a_claim_under_the_limit(client: TestClient) -> None:
    llm = stub(
        call("get_claim", claim_id="CLM-1001"),
        decide("CLM-1001", "approve", 420),
        call("pay_claim", claim_id="CLM-1001", amount=420),
        AIMessage(content="Approved and paid."),
    )
    assert main.run("CLM-1001", "t1", llm, http(client), 0) == "Approved and paid."
    result = claim(client, "CLM-1001")
    assert result["status"] == "decided"
    assert result["decision"] == "approve"
    assert result["paid_amount"] == 420
    assert {"tool_call", "tool_result", "agent_message"} <= set(
        kinds(client, "CLM-1001")
    )


def test_declines_a_claim(client: TestClient) -> None:
    llm = stub(decide("CLM-1004", "decline", 0), AIMessage(content="Declined."))
    main.run("CLM-1004", "t2", llm, http(client), 0)
    assert claim(client, "CLM-1004")["decision"] == "decline"


def test_claim_history_tool_resolves_the_customer_from_claim_id(
    client: TestClient,
) -> None:
    llm = stub(
        call("get_claim_history", claim_id="CLM-1004"),
        AIMessage(content="History read."),
    )
    assert main.run("CLM-1004", "history-tool", llm, http(client), 0) == "History read."
    result = claim(client, "CLM-1004")
    assert result["decision"] == "refer"
    assert result["status"] == "decided"


def test_policy_tool_resolves_the_policy_from_claim_id(
    client: TestClient,
) -> None:
    llm = stub(
        call("get_policy", claim_id="CLM-1001"),
        AIMessage(content="Policy read."),
    )
    assert main.run("CLM-1001", "policy-tool", llm, http(client), 0) == "Policy read."
    result = claim(client, "CLM-1001")
    assert result["decision"] == "refer"
    assert result["status"] == "decided"


def test_payout_tool_normalizes_claim_item_categories(
    client: TestClient,
) -> None:
    llm = stub(
        call(
            "calculate_payout",
            claim_id="CLM-1001",
            benefit="flight delay",
            lines=[
                {"category": "accommodation", "amount": 245},
                {"category": "meals", "amount": 95},
                {"category": "transport", "amount": 80},
            ],
        ),
        AIMessage(content="Payout calculated."),
    )
    assert (
        main.run("CLM-1001", "payout-tool", llm, http(client), 0)
        == "Payout calculated."
    )
    result = claim(client, "CLM-1001")
    assert result["decision"] == "refer"
    assert result["status"] == "decided"


def test_payout_benefit_normalizes_aliases_and_claim_types() -> None:
    assert payout_benefit("flight delay", "trip_delay") == "trip_delay"
    assert payout_benefit("unknown benefit", "emergency_medical") == "emergency_medical"
    with pytest.raises(ValueError, match="Unsupported payout benefit"):
        payout_benefit("unknown benefit", "unknown claim type")


def test_payout_lines_preserves_valid_kinds_and_infers_missing_shape() -> None:
    lines = payout_lines(
        [
            {"description": "Cash", "amount": 20, "kind": "cash"},
            {"description": "Airport hotel", "amount": 245},
            {"description": "Unknown item", "amount": 10},
            {"amount": 30},
        ],
        [
            {
                "description": "Airport hotel, one night",
                "category": "accommodation",
                "amount": 245,
            }
        ],
    )
    assert [line["kind"] for line in lines] == ["cash", "hotel", "expense", "expense"]
    assert [line["description"] for line in lines] == [
        "Cash",
        "Airport hotel",
        "Unknown item",
        "Claim line 4",
    ]


def test_guardrail_blocks_a_payout_over_the_limit(client: TestClient) -> None:
    llm = stub(
        decide("CLM-1003", "approve", 3800),
        call("pay_claim", claim_id="CLM-1003", amount=3800),
        AIMessage(content="Waiting for sign-off."),
    )
    main.run("CLM-1003", "t3", llm, http(client), 0)
    result = claim(client, "CLM-1003")
    assert result["status"] == "waiting_for_sign_off"
    assert result["paid_amount"] is None
    assert any("Blocked" in e["message"] for e in result["events"])


def test_backend_refuses_even_without_the_guardrail(client: TestClient) -> None:
    api = start_direct_claim(BackendApi(http(client)), "CLM-1003")
    api.record_decision(
        "CLM-1003", "approve", 3800, "Covered", "Section 1", "UnderCover Agent"
    )
    with pytest.raises(BackendError) as refused:
        api.pay_claim("CLM-1003", 3800)
    assert refused.value.status_code == 403


def test_refers_when_the_model_never_decides(client: TestClient) -> None:
    main.run("CLM-1005", "t4", stub(AIMessage(content="I give up.")), http(client), 0)
    result = claim(client, "CLM-1005")
    assert result["decision"] == "refer"
    assert result["status"] == "decided"


def test_a_backend_refusal_goes_back_to_the_model(client: TestClient) -> None:
    llm = stub(decide("CLM-1006", "approve", 99999), AIMessage(content="Refused."))
    main.run("CLM-1006", "t5", llm, http(client), 0)
    messages = [e["message"] for e in claim(client, "CLM-1006")["events"]]
    assert any("Refused by the backend" in m for m in messages)


def test_a_failure_is_logged_and_raised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(StubModel):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            raise RuntimeError("model down")

    monkeypatch.setattr(main, "agent_runtime", lambda: main.DEFAULT_AGENT_RUNTIME)
    with pytest.raises(RuntimeError):
        main.run("CLM-1007", "t6", Broken(messages=iter([])), http(client), 0)
    result = claim(client, "CLM-1007")
    assert result["status"] == "error"
    expected_error = (
        "The agent could not finish claim CLM-1007 automatically. "
        "A handler should review and retry."
    )
    assert result["error_reason"] == expected_error
    assert "error" in kinds(client, "CLM-1007")


def test_provider_reasoning_is_logged_when_available(client: TestClient) -> None:
    api = start_direct_claim(BackendApi(http(client)), "CLM-1008")
    middleware = StepLoggingMiddleware(api, "CLM-1008")
    middleware.after_model(
        {
            "messages": [
                AIMessage(
                    content="I need the policy wording.",
                    additional_kwargs={"reasoning": "Read the coverage terms first."},
                )
            ]
        },
        None,
    )

    events = claim(client, "CLM-1008")["events"]
    assert [event["kind"] for event in events] == ["agent_message", "agent_reasoning"]
    assert events[1]["message"] == "Read the coverage terms first."


def test_tools_are_retried_on_network_errors(client: TestClient) -> None:
    failures = {"left": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/policies/") and failures["left"]:
            failures["left"] -= 1
            raise httpx.ConnectError("flaky")
        real = client.request(
            request.method,
            request.url.path,
            content=request.content,
            headers={"content-type": "application/json"},
        )
        return httpx.Response(real.status_code, json=real.json())

    flaky = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://testserver"
    )
    llm = stub(
        call("get_policy", claim_id="CLM-1008"),
        AIMessage(content="Read it."),
    )
    assert main.run("CLM-1008", "t7", llm, flaky, 0) == "Read it."
    assert failures["left"] == 0


def test_calculate_is_arithmetic_only() -> None:
    assert evaluate(__import__("ast").parse("1200 - 250 * 2", mode="eval").body) == 700
    with pytest.raises(ValueError, match="only numbers"):
        evaluate(__import__("ast").parse("__import__('os')", mode="eval").body)


def test_model_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    assert main.model().model_name == "deepseek/deepseek-v4.1-flash"
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert main.model().model_name == "openrouter/free"


def test_ollama_runtime_uses_ollama_chat(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool_call = SimpleNamespace(
        function=SimpleNamespace(
            name="submit_decision",
            arguments={
                "claim_id": "CLM-1004",
                "decision": "decline",
                "payout": 0,
                "reason": "Excluded by the wording.",
                "policy_section": "Section 2",
            },
        )
    )
    replies = iter(
        [
            SimpleNamespace(
                message=SimpleNamespace(content=None, tool_calls=[tool_call])
            ),
            SimpleNamespace(
                message=SimpleNamespace(content="Declined.", tool_calls=None)
            ),
        ]
    )
    calls: list[dict[str, Any]] = []

    def chat(**kwargs: Any) -> Any:  # noqa: ANN401
        calls.append(kwargs)
        return next(replies)

    monkeypatch.setenv("AGENT_RUNTIME", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma3:1b")
    monkeypatch.setattr(main.ollama, "chat", chat)

    assert main.run("CLM-1004", "t8", client=http(client), retry_delay=0) == "Declined."
    assert calls[0]["model"] == "gemma3:1b"
    assert calls[0]["tools"][0]["type"] == "function"
    assert claim(client, "CLM-1004")["decision"] == "decline"


def test_agent_runtime_rejects_unknown_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_RUNTIME", "unknown")
    with pytest.raises(ValueError, match="AGENT_RUNTIME"):
        main.agent_runtime()


def test_openrouter_reasoning_is_kept_on_the_message() -> None:
    llm = ReasoningChatOpenAI(model="test", api_key=SecretStr("x"))
    result = llm._create_chat_result(  # noqa: SLF001
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Decline.",
                        "reasoning": "Cover excludes pre-existing conditions.",
                    },
                    "finish_reason": "stop",
                }
            ]
        }
    )
    message = result.generations[0].message
    assert message.additional_kwargs["reasoning"] == (
        "Cover excludes pre-existing conditions."
    )
