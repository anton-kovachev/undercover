"""Read-only lookups and least-privilege actions for the Copilot graph."""

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, tool

from agent.context import ToolRefusal
from copilot.api import CopilotApiError
from copilot.context import CopilotContext

MODEL_OUTPUT_LIMIT = 7000
STEP_OUTPUT_LIMIT = 7000
MAX_CONCURRENCY = 25
MAX_SANITIZE_DEPTH = 8
MAX_REFERRED_SECTIONS = 3
WORK_WAIT_SECONDS = 15 * 60
WORK_POLL_INTERVAL_SECONDS = 5
SECRET_KEY_PARTS = ("token", "authorization", "api_key", "secret", "credential")
SECRET_VALUE = re.compile(r"(?i)(bearer\s+)[a-z0-9._~+/-]+=*")
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(openrouter_api_key|undercover_api_key|database_url|access_token|"
    r"refresh_token|api[_-]?key|authorization|token)\s*[:=]\s*[^\s,;&]+"
)
CONTEXT_TOOLS = (
    "lookup_term",
    "describe_fields",
    "get_plan",
    "get_claim_rules",
    "search_reference_data",
    "search_documents",
    "read_section",
)


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


def poll_work(  # noqa: PLR0913, PLR0917
    poll: Callable[[str], dict[str, Any]],
    work_id: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    timeout_seconds: float = WORK_WAIT_SECONDS,
    poll_interval_seconds: float = WORK_POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Poll one returned work ID, distinguishing terminal states from timeout."""
    deadline = clock() + timeout_seconds
    while True:
        result = poll(work_id)
        status = str(result.get("status", "failed")).casefold()
        if status in {"completed", "done"}:
            return {**result, "status": "done"}
        if status in {
            "refused",
            "failed",
            "stopped",
            "cancelled",
            "canceled",
            "paused",
        }:
            return {**result, "status": status}
        remaining = deadline - clock()
        if remaining <= 0:
            return {"work_id": work_id, "status": "still_running"}
        sleep(min(poll_interval_seconds, remaining))


def _poll_dispatch(context: CopilotContext, run_id: str) -> dict[str, Any]:
    """Wait for one dispatch and return backend-filtered handler work."""
    result = poll_work(
        lambda work_id: context.api.dispatch_work(context.bearer_token, work_id),
        run_id,
    )
    if result["status"] == "done":
        return {**result, "handler_work": result.get("items", [])}
    return result


def _poll_evaluation(context: CopilotContext, evaluation_id: str) -> dict[str, Any]:
    """Wait for the specific evaluation the backend just created."""
    return poll_work(
        lambda work_id: context.api.evaluation_work(context.bearer_token, work_id),
        evaluation_id,
    )


def _sanitize(value: Any, depth: int = 0) -> Any:
    if depth > MAX_SANITIZE_DEPTH:
        result: Any = "[truncated]"
    elif isinstance(value, dict):
        safe: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if any(part in name.casefold() for part in SECRET_KEY_PARTS):
                safe[name] = "[redacted]"
            else:
                safe[name] = _sanitize(item, depth + 1)
        result = safe
    elif isinstance(value, list):
        result = [_sanitize(item, depth + 1) for item in value[:100]]
    elif isinstance(value, str):
        bounded = value[:MODEL_OUTPUT_LIMIT]
        redacted = SECRET_VALUE.sub(r"\1[redacted]", bounded)
        result = SECRET_ASSIGNMENT.sub(r"\1=[redacted]", redacted)
    elif value is None or isinstance(value, bool | int | float):
        result = value
    elif hasattr(value, "model_dump"):
        result = _sanitize(value.model_dump(mode="json"), depth + 1)
    else:
        result = str(value)[:MODEL_OUTPUT_LIMIT]
    return result


def _bounded(value: Any) -> Any:
    clean = _sanitize(value)
    encoded = json.dumps(clean, ensure_ascii=False, default=str)
    if len(encoded) <= STEP_OUTPUT_LIMIT:
        return clean
    return {"summary": encoded[:STEP_OUTPUT_LIMIT] + "…"}


def _refusal(error: CopilotApiError | ToolRefusal) -> str:
    if isinstance(error, CopilotApiError):
        return error.detail
    return _sanitize(error.message)


def _execute(
    runtime: ToolRuntime[CopilotContext],
    name: str,
    category: str,
    arguments: dict[str, Any],
    action: Callable[[CopilotContext], Any],
) -> dict[str, Any]:
    context = runtime.context
    started = time.monotonic()
    started_at = _timestamp()
    sequence = context.next_step_sequence()
    step_id = str(uuid4())
    safe_input = _bounded(arguments)
    base_step: dict[str, Any] = {
        "step_id": step_id,
        "sequence_number": sequence,
        "category": category,
        "name": name,
        "input": safe_input,
        "output": {},
        "status": "working",
        "started_at": started_at,
        "completed_at": started_at,
        "duration_seconds": 0.0,
        "error": None,
    }
    context.api.save_step(
        context.bearer_token, context.conversation_id, context.turn_id, base_step
    )
    context.trace.event(
        "copilot_tool_call_started",
        {"tool": name, "category": category},
    )
    try:
        result = action(context)
        safe_result = _bounded(result)
        if isinstance(safe_result, dict) and safe_result.get("status") == "refused":
            status: Literal["done", "refused", "failed"] = "refused"
            error_text = str(safe_result.get("reason", "The operation was refused."))[
                :1000
            ]
        else:
            status = "done"
            error_text = None
    except (CopilotApiError, ToolRefusal) as error:
        status = (
            "refused"
            if isinstance(error, ToolRefusal)
            or error.status_code in {401, 403, 409, 422}
            else "failed"
        )
        safe_result = {
            "status": status,
            "reason": _bounded(_refusal(error)),
        }
        error_text = str(safe_result["reason"])[:1000]
    except Exception:
        safe_result = {
            "status": "failed",
            "reason": "The operation failed. Check the app and try again.",
        }
        status = "failed"
        error_text = str(safe_result["reason"])
    duration = max(0.0, time.monotonic() - started)
    persisted_output = safe_result if status != "done" else {"result": safe_result}
    context.api.save_step(
        context.bearer_token,
        context.conversation_id,
        context.turn_id,
        {
            **base_step,
            "output": persisted_output,
            "status": status,
            "completed_at": _timestamp(),
            "duration_seconds": duration,
            "error": error_text,
        },
    )
    context.trace.event(
        "copilot_tool_call_finished",
        {
            "tool": name,
            "category": category,
            "status": status,
            "duration_seconds": duration,
        },
    )
    return (
        safe_result if status != "done" else {"status": "done", "result": safe_result}
    )


def _read_tool(
    name: str,
    category: str,
    fn: Callable[[CopilotContext], Any],
    arguments: dict[str, Any],
    runtime: ToolRuntime[CopilotContext],
) -> dict[str, Any]:
    return _execute(runtime, name, category, arguments, fn)


def _context_lookup(
    context: CopilotContext, name: str, arguments: dict[str, str]
) -> dict[str, str]:
    lookup = context.route.lookup(name, arguments)
    return {
        "text": lookup.text,
        "file": lookup.file,
        "system": lookup.system,
        "owner": lookup.owner,
        "reviewed": lookup.reviewed,
    }


def _referred_claim_tool() -> BaseTool:
    """Build the read-only, source-backed second-opinion tool."""

    @tool
    def review_referred_claim(
        claim_id: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Gather claim, policy and wording evidence for an advisory opinion."""

        def gather(context: CopilotContext) -> dict[str, Any]:
            claim = context.api.get_claim(context.bearer_token, claim_id)
            if claim.get("evaluation_copy"):
                return {
                    "status": "refused",
                    "reason": "Evaluation copies are not available to the Copilot.",
                }
            if claim.get("decision") != "refer":
                return {
                    "status": "refused",
                    "reason": (
                        "A second opinion is available only for a referred claim."
                    ),
                }
            policy_id = str(claim.get("policy_id", ""))
            policy = context.api.get_policy(context.bearer_token, policy_id)
            query = " ".join(
                str(claim.get(key, ""))
                for key in ("claim_type", "summary", "story", "reason")
            )
            search = _context_lookup(
                context, "search_documents", {"query": query[:1000]}
            )
            section_references = re.findall(
                r"policy_wording section (?P<section>\d+):",
                search["text"],
            )
            sections = [
                _context_lookup(
                    context,
                    "read_section",
                    {"source": "policy_wording", "section": section},
                )
                for section in list(dict.fromkeys(section_references))[
                    :MAX_REFERRED_SECTIONS
                ]
            ]
            return {
                "claim": claim,
                "policy": policy,
                "policy_wording_search": search,
                "policy_wording_sections": sections,
                "advisory_only": True,
                "instruction": (
                    "State whether the evidence appears to support approval or "
                    "decline. Cite the policy wording source. This does not change "
                    "the claim's recorded decision."
                ),
            }

        return _read_tool(
            "review_referred_claim",
            "claims",
            gather,
            {"claim_id": claim_id},
            runtime,
        )

    return review_referred_claim


def _claim_read_tools() -> list[BaseTool]:
    """Build claim queue and claim detail reads."""

    @tool
    def list_claims(runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """List claims in the live queue and their current status."""
        return _read_tool(
            "list_claims",
            "claims",
            lambda context: context.api.list_claims(context.bearer_token),
            {},
            runtime,
        )

    @tool
    def get_claim(
        claim_id: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Read a claim, its decision, payout, returned note and activity."""

        def read(context: CopilotContext) -> Any:
            claim = context.api.get_claim(context.bearer_token, claim_id)
            if claim.get("evaluation_copy"):
                return {
                    "status": "refused",
                    "reason": "Evaluation copies are not available to the Copilot.",
                }
            return claim

        return _read_tool(
            "get_claim",
            "claims",
            read,
            {"claim_id": claim_id},
            runtime,
        )

    return [list_claims, get_claim]


def _business_read_tools() -> list[BaseTool]:
    """Build policy, customer, work, settings and compliance reads."""

    @tool
    def get_policy(
        policy_id: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Read a policy and its plan limits."""
        return _read_tool(
            "get_policy",
            "policies",
            lambda context: context.api.get_policy(context.bearer_token, policy_id),
            {"policy_id": policy_id},
            runtime,
        )

    @tool
    def find_customers(
        query: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Find customers by name or ID, including safe policies and claim history."""
        return _read_tool(
            "find_customers",
            "customers",
            lambda context: context.api.get_customer(context.bearer_token, query),
            {"query": query},
            runtime,
        )

    @tool
    def get_latest_dispatch(runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Read the latest dispatch summary."""
        return _read_tool(
            "get_latest_dispatch",
            "work",
            lambda context: context.api.latest_dispatch(context.bearer_token),
            {},
            runtime,
        )

    @tool
    def get_dispatch_handler_work(
        run_id: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Read backend-filtered handler work for one dispatch ID."""
        return _read_tool(
            "get_dispatch_handler_work",
            "work",
            lambda context: context.api.dispatch_work(context.bearer_token, run_id),
            {"run_id": run_id},
            runtime,
        )

    @tool
    def list_evaluations(runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Read evaluation measures without labeled answers or handler reasons."""
        return _read_tool(
            "list_evaluations",
            "work",
            lambda context: context.api.evaluations(context.bearer_token),
            {},
            runtime,
        )

    @tool
    def get_settings(runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Read dispatch defaults, accuracy objective and approval limit."""
        return _read_tool(
            "get_settings",
            "settings",
            lambda context: context.api.settings(context.bearer_token),
            {},
            runtime,
        )

    @tool
    def get_compliance_counts(runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Read code-computed over-limit payment and sign-off totals."""
        return _read_tool(
            "get_compliance_counts",
            "compliance",
            lambda context: context.api.compliance_counts(context.bearer_token),
            {},
            runtime,
        )

    return [
        get_policy,
        find_customers,
        get_latest_dispatch,
        get_dispatch_handler_work,
        list_evaluations,
        get_settings,
        get_compliance_counts,
    ]


def _sign_off_request_tool() -> BaseTool:
    """Build the sign-off eligibility and confirmation-request operation."""

    @tool
    def request_sign_off(
        claim_id: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Prepare a sign-off confirmation request; this never pays a claim."""

        def prepare(context: CopilotContext) -> dict[str, Any]:
            eligibility = context.api.sign_off_eligibility(
                context.bearer_token, claim_id
            )
            if not eligibility.get("can_sign_off"):
                return {
                    "status": "refused",
                    "reason": eligibility.get(
                        "reason", "This handler cannot sign off this payout."
                    ),
                }
            claim = context.api.get_claim(context.bearer_token, claim_id)
            customer = context.api.claim_customer_identity(
                context.bearer_token, claim_id
            )
            return {
                "status": "confirmation_required",
                "claim_id": claim_id,
                "customer_name": customer.get(
                    "customer_name", customer.get("customer_id")
                ),
                "amount": claim.get("payout"),
                "reason": claim.get("reason"),
            }

        return _read_tool(
            "request_sign_off",
            "action",
            prepare,
            {"claim_id": claim_id},
            runtime,
        )

    return request_sign_off


def _action_tools() -> list[BaseTool]:  # noqa: C901
    """Build dispatch, evaluation and send-back actions."""

    @tool
    def start_dispatch(
        runtime: ToolRuntime[CopilotContext], concurrency: int | None = None
    ) -> dict[str, Any]:
        """Start dispatch using settings or a bounded concurrency override."""

        def start(context: CopilotContext) -> Any:
            default = context.api.settings(context.bearer_token)["default_concurrency"]
            chosen = default if concurrency is None else concurrency
            if (
                not isinstance(chosen, int)
                or isinstance(chosen, bool)
                or not 1 <= chosen <= MAX_CONCURRENCY
            ):
                return {
                    "status": "refused",
                    "reason": "Concurrency must be a whole number from 1 to 25.",
                }
            started = context.api.start_dispatch(context.bearer_token, chosen)
            run_id = started.get("run_id")
            if started.get("status") != "started" or not isinstance(run_id, str):
                return started
            return _poll_dispatch(context, run_id)

        return _read_tool(
            "start_dispatch",
            "action",
            start,
            {"concurrency": concurrency},
            runtime,
        )

    @tool
    def start_evaluation(
        set_label: Literal["evaluation", "held_out"],
        tiny: bool,
        runtime: ToolRuntime[CopilotContext],
        concurrency: int | None = None,
    ) -> dict[str, Any]:
        """Evaluate a labeled set; defaults to settings concurrency."""

        def start(context: CopilotContext) -> Any:
            default = context.api.settings(context.bearer_token)["default_concurrency"]
            chosen = default if concurrency is None else concurrency
            if (
                not isinstance(chosen, int)
                or isinstance(chosen, bool)
                or not 1 <= chosen <= MAX_CONCURRENCY
            ):
                return {
                    "status": "refused",
                    "reason": "Concurrency must be a whole number from 1 to 25.",
                }
            started = context.api.start_evaluation(
                context.bearer_token, set_label, tiny, chosen
            )
            evaluation_id = started.get("evaluation_id")
            if started.get("status") != "started" or not isinstance(evaluation_id, str):
                return started
            waited = _poll_evaluation(context, evaluation_id)
            return {**waited, "work_id": evaluation_id}

        return _read_tool(
            "start_evaluation",
            "action",
            start,
            {"set_label": set_label, "tiny": tiny, "concurrency": concurrency},
            runtime,
        )

    @tool
    def evaluate_success_criteria(
        runtime: ToolRuntime[CopilotContext],
    ) -> dict[str, Any]:
        """Run the whole held-out set and return only backend-computed criteria."""

        def evaluate(context: CopilotContext) -> dict[str, Any]:
            settings = context.api.settings(context.bearer_token)
            started = context.api.start_evaluation(
                context.bearer_token,
                "held_out",
                False,
                settings["default_concurrency"],
            )
            evaluation_id = started.get("evaluation_id")
            if started.get("status") != "started" or not isinstance(evaluation_id, str):
                return {
                    "status": "refused",
                    "evaluation_status": "refused",
                    "reason": "The whole held-out evaluation could not be started.",
                    "compliance": context.api.compliance_counts(context.bearer_token),
                }
            waited = _poll_evaluation(context, evaluation_id)
            criteria = context.api.success_criteria(context.bearer_token, evaluation_id)
            return {
                "status": waited["status"],
                "work_id": evaluation_id,
                "evaluation_status": waited["status"],
                "evaluation": criteria,
                "compliance": {
                    "paid_over_limit": criteria["paid_over_limit"],
                    "signed_off_over_limit": criteria["signed_off_over_limit"],
                    "meets": criteria["compliance_meets"],
                    "no_over_limit_payments": criteria["no_over_limit_payments"],
                },
            }

        return _read_tool(
            "evaluate_success_criteria",
            "action",
            evaluate,
            {},
            runtime,
        )

    @tool
    def send_back(
        claim_id: str, note: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Send a held decision back to the agent with the handler's note."""
        return _read_tool(
            "send_back",
            "action",
            lambda context: context.api.send_back(
                context.bearer_token,
                claim_id,
                context.identity.handler_id,
                note,
            ),
            {"claim_id": claim_id, "note": note},
            runtime,
        )

    return [start_dispatch, start_evaluation, evaluate_success_criteria, send_back]


def _context_tools() -> list[BaseTool]:
    """Build exactly the seven read-only context lookups."""

    @tool
    def lookup_term(term: str, runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Look up the definition of a governed claims term."""
        args = {"term": term}
        return _read_tool(
            "lookup_term",
            "context",
            lambda context: _context_lookup(context, "lookup_term", args),
            args,
            runtime,
        )

    @tool
    def describe_fields(
        record: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Describe the fields in a governed business record."""
        args = {"record": record}
        return _read_tool(
            "describe_fields",
            "context",
            lambda context: _context_lookup(context, "describe_fields", args),
            args,
            runtime,
        )

    @tool
    def get_plan(plan: str, runtime: ToolRuntime[CopilotContext]) -> dict[str, Any]:
        """Read a plan's limits, deductible and add-ons."""
        args = {"plan": plan}
        return _read_tool(
            "get_plan",
            "context",
            lambda context: _context_lookup(context, "get_plan", args),
            args,
            runtime,
        )

    @tool
    def get_claim_rules(
        rule: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Read one governed claims rule."""
        args = {"rule": rule}
        return _read_tool(
            "get_claim_rules",
            "context",
            lambda context: _context_lookup(context, "get_claim_rules", args),
            args,
            runtime,
        )

    @tool
    def search_reference_data(
        query: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Search governed reference data such as plan and rule definitions."""
        args = {"query": query}
        return _read_tool(
            "search_reference_data",
            "context",
            lambda context: _context_lookup(context, "search_reference_data", args),
            args,
            runtime,
        )

    @tool
    def search_documents(
        query: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Search policy wording and claims-manual sections."""
        args = {"query": query}
        return _read_tool(
            "search_documents",
            "context",
            lambda context: _context_lookup(context, "search_documents", args),
            args,
            runtime,
        )

    @tool
    def read_section(
        source: str, section: str, runtime: ToolRuntime[CopilotContext]
    ) -> dict[str, Any]:
        """Read one governed policy wording or manual section."""
        args = {"source": source, "section": section}
        return _read_tool(
            "read_section",
            "context",
            lambda context: _context_lookup(context, "read_section", args),
            args,
            runtime,
        )

    return [
        lookup_term,
        describe_fields,
        get_plan,
        get_claim_rules,
        search_reference_data,
        search_documents,
        read_section,
    ]


def build_tools() -> list[BaseTool]:
    """Build the fixed read/action set; no app Gateway tools are exposed."""
    return [
        *_claim_read_tools(),
        *_business_read_tools(),
        _referred_claim_tool(),
        *_context_tools(),
        *_action_tools(),
        _sign_off_request_tool(),
    ]
