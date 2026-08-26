from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from .config import Settings
from .errors import require_configured
from .models import ApprovalResult, HistoryFinding, IntakeResult, OrderDetails, PolicyFinding, Recommendation

TModel = TypeVar("TModel", bound=BaseModel)
_FOUNDRY_CITATION = re.compile(r"【[^】]+】")


def _discard_missing_ssl_cert_override() -> None:
    ssl_cert_file = os.environ.get("SSL_CERT_FILE")
    if ssl_cert_file and not Path(ssl_cert_file).is_file():
        os.environ.pop("SSL_CERT_FILE", None)


class ContosoFoundryClient(Protocol):
    """Boundary between lab orchestration code and Foundry-hosted agents/tools."""

    async def run_complaint_advisor(self, complaint_text: str) -> str: ...

    async def run_intake(self, complaint_text: str) -> IntakeResult: ...

    async def run_policy(self, intake: IntakeResult) -> PolicyFinding: ...

    async def write_response(
        self,
        intake: IntakeResult,
        policy_finding: PolicyFinding,
        order_details: OrderDetails | None = None,
        recommendation: Recommendation | None = None,
    ) -> str: ...

    async def lookup_order(self, order_id: str | None) -> OrderDetails: ...

    async def search_history(self, intake: IntakeResult, customer_id: str | None) -> HistoryFinding: ...

    async def resolve(
        self,
        intake: IntakeResult,
        order_details: OrderDetails,
        policy_finding: PolicyFinding,
        history: HistoryFinding,
    ) -> Recommendation: ...

    async def request_approval(self, recommendation: Recommendation, order_details: OrderDetails) -> ApprovalResult: ...


class FoundryAgentClient:
    """Adapter placeholder for Microsoft Agent Framework + Foundry-hosted agents.

    Keep all SDK-specific code in this file. The iteration files stay
    orchestration-only so the lab clearly separates:

    - agent contracts: models.py
    - agent/tool transport: foundry_client.py
    - workflow shape: iteration1/2/3 files

    Helpful references while filling in TODOs:

    - Microsoft Learn — Foundry provider:
      https://learn.microsoft.com/en-us/agent-framework/agents/providers/microsoft-foundry
    - Microsoft Learn — Tools overview:
      https://learn.microsoft.com/en-us/agent-framework/agents/tools/
    - Python samples:
      https://github.com/microsoft/agent-framework/tree/main/python/samples/01-get-started
    - First Foundry agent sample:
      https://github.com/microsoft/agent-framework/blob/main/python/samples/01-get-started/01_hello_agent.py
    - Function tool sample:
      https://github.com/microsoft/agent-framework/blob/main/python/samples/01-get-started/02_add_tools.py
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.project_endpoint = require_configured(settings.foundry_project_endpoint, "FOUNDRY_PROJECT_ENDPOINT")
        self.knowledge_base = settings.foundry_iq_knowledge_base_id or settings.foundry_iq_knowledge_base_name

    async def run_complaint_advisor(self, complaint_text: str) -> str:
        """Call the single-agent Complaint Advisor for Iteration 1.

        This method intentionally keeps Iteration 1 as one grounded agent. Do not
        implement this by chaining Intake + Policy + Response Writer; that split
        belongs to Iteration 2.
        """
        raw = await self._run_agent(
            agent_name="Complaint Advisor",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="complaint_advisor.md",
            payload={
                "complaintText": complaint_text,
                "knowledgeBase": self.knowledge_base,
                "requiredSources": ["returns-policy.md", "tone-of-voice.md"],
            },
            expected_shape="Plain text with STEP 1 — UNDERSTAND, STEP 2 — POLICY VERDICT, and STEP 3 — DRAFT REPLY.",
        )
        if not isinstance(raw, str):
            raise TypeError("Complaint Advisor must return the three-step plain-text advisor response")
        return raw

    async def run_intake(self, complaint_text: str) -> IntakeResult:
        """Call the Intake Agent and validate the JSON contract."""
        raw = await self._run_agent(
            agent_name="Intake Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="intake_agent.md",
            payload={"complaintText": complaint_text},
            expected_shape="IntakeResult JSON only; no markdown fences; no prose.",
        )
        return self._validate_json_contract(raw, IntakeResult, "Intake Agent")

    async def run_policy(self, intake: IntakeResult) -> PolicyFinding:
        """Call the Policy Agent grounded in Foundry IQ / agent knowledge."""
        raw = await self._run_agent(
            agent_name="Policy Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="policy_agent.md",
            payload={
                "category": intake.category,
                "summary": intake.summary,
                "knowledgeBase": self.knowledge_base,
                "requiredSource": "returns-policy.md",
            },
            expected_shape="PolicyFinding JSON only, with exact clause text from returns-policy.md.",
        )
        return self._validate_json_contract(raw, PolicyFinding, "Policy Agent")

    async def write_response(
        self,
        intake: IntakeResult,
        policy_finding: PolicyFinding,
        order_details: OrderDetails | None = None,
        recommendation: Recommendation | None = None,
    ) -> str:
        """Call the Response Writer Agent grounded in the tone guide."""
        raw = await self._run_agent(
            agent_name="Response Writer Agent",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="response_writer_agent.md",
            payload={
                "intake": intake.model_dump(),
                "policyFinding": policy_finding.model_dump(exclude={"clause", "requiresManagerApproval"}),
                "orderDetails": order_details.model_dump() if order_details else None,
                "recommendation": recommendation.model_dump() if recommendation else None,
                "knowledgeBase": self.knowledge_base,
                "requiredSource": "tone-of-voice.md",
            },
            expected_shape="Plain customer-facing email text, 120-180 words, no internal references.",
        )
        if not isinstance(raw, str):
            raise TypeError("Response Writer Agent must return plain text")
        return _FOUNDRY_CITATION.sub("", raw).strip()

    async def lookup_order(self, order_id: str | None) -> OrderDetails:
        """Call the Foundry order lookup tool.

        TODO:
        1. Upload `data/orders.csv` to Foundry IQ OR expose an approved order API
           through a Foundry tool / MCP server / Logic App.
        2. Implement `_call_foundry_tool(...)` so this method calls that tool.
        3. Ensure unknown order IDs return `found:false` and all business fields
           null. The `OrderDetails` model enforces this.
        """
        raw = await self._run_agent(
            agent_name="Order Lookup Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="order_lookup_agent.md",
            payload={"orderId": order_id},
            expected_shape="OrderDetails JSON only; unknown orders must have found=false and null business fields.",
        )
        return self._validate_json_contract(raw, OrderDetails, "Order Lookup Tool")

    async def search_history(self, intake: IntakeResult, customer_id: str | None) -> HistoryFinding:
        """Call the Foundry history search tool.

        TODO:
        1. Upload `data/past-tickets.csv` to Foundry IQ OR expose a support-ticket
           search service through a Foundry tool / MCP server / Logic App.
        2. Return at most 3 similar cases.
        3. Match on category and product type, not on customer name.
        """
        raw = await self._run_agent(
            agent_name="History Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="history_agent.md",
            payload={
                "category": intake.category,
                "summary": intake.summary,
                "customerId": customer_id,
            },
            expected_shape="HistoryFinding JSON only with at most three similar cases.",
        )
        return self._validate_json_contract(raw, HistoryFinding, "History Search Tool")

    async def resolve(
        self,
        intake: IntakeResult,
        order_details: OrderDetails,
        policy_finding: PolicyFinding,
        history: HistoryFinding,
    ) -> Recommendation:
        """Call the Resolution Agent and validate its recommendation."""
        policy_for_resolution = policy_finding
        if (
            policy_finding.eligible
            and policy_finding.remedy == "refund"
            and policy_finding.maxAmount == 0
            and order_details.found
            and order_details.amount is not None
        ):
            policy_for_resolution = policy_finding.model_copy(update={"maxAmount": order_details.amount})

        raw = await self._run_agent(
            agent_name="Resolution Agent",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="resolution_agent.md",
            payload={
                "intake": intake.model_dump(),
                "orderDetails": order_details.model_dump(),
                "policyFinding": policy_for_resolution.model_dump(),
                "history": history.model_dump(),
            },
            expected_shape="Recommendation JSON only. Never exceed policyFinding.maxAmount.",
        )
        return self._validate_json_contract(raw, Recommendation, "Resolution Agent")

    async def request_approval(self, recommendation: Recommendation, order_details: OrderDetails) -> ApprovalResult:
        """Call the human approval tool.

        TODO:
        1. For the lab, this can be a lightweight Foundry tool that returns
           `{decision: approve|reject|modify, refundAmount?: number, note?: string}`.
        2. In a real project, back this with Teams approvals, Logic Apps, a service
           desk workflow, or another auditable human approval system.
        3. Keep approval mandatory for refunds over $200 and suspected fraud.
        """
        raw = await self._call_foundry_tool(
            tool_name="human-approval",
            arguments={
                "recommendation": recommendation.model_dump(),
                "orderDetails": order_details.model_dump(),
            },
            source_hint="Wire this to your workshop approval channel, Logic App, Teams approval, or equivalent Foundry tool.",
        )
        return self._validate_json_contract(raw, ApprovalResult, "Human Approval Tool")

    async def _run_agent(
        self,
        agent_name: str,
        model_deployment: str,
        instructions_file: str,
        payload: dict[str, Any],
        expected_shape: str,
    ) -> Any:
        """Call a service-managed Foundry agent through Agent Framework.

        The published agent definition owns its model, instructions, and Foundry IQ
        MCP connections. The local prompt is still checked into the prompt pack so
        portal and pro-code instructions can be reviewed and versioned together.
        """
        from agent_framework.foundry import FoundryAgent
        from azure.identity import AzureCliCredential

        agent_references = {
            "Complaint Advisor": (
                self.settings.complaint_advisor_agent_name,
                self.settings.complaint_advisor_agent_version,
            ),
            "Intake Agent": (self.settings.intake_agent_name, self.settings.intake_agent_version),
            "Policy Agent": (self.settings.policy_agent_name, self.settings.policy_agent_version),
            "Response Writer Agent": (
                self.settings.response_writer_agent_name,
                self.settings.response_writer_agent_version,
            ),
            "Order Lookup Agent": (
                self.settings.order_lookup_agent_name,
                self.settings.order_lookup_agent_version,
            ),
            "History Agent": (self.settings.history_agent_name, self.settings.history_agent_version),
            "Resolution Agent": (
                self.settings.resolution_agent_name,
                self.settings.resolution_agent_version,
            ),
        }
        try:
            published_name, published_version = agent_references[agent_name]
        except KeyError as exc:
            raise NotImplementedError(f"{agent_name} will be wired in Iteration 3") from exc

        _discard_missing_ssl_cert_override()
        _ = model_deployment
        prompt_path = self.settings.prompts_dir / instructions_file
        prompt_path.read_text(encoding="utf-8")

        agent = FoundryAgent(
            project_endpoint=self.project_endpoint,
            agent_name=published_name,
            agent_version=published_version,
            credential=AzureCliCredential(),
        )
        if agent_name in {"Complaint Advisor", "Intake Agent"}:
            message = str(payload["complaintText"])
        else:
            message = json.dumps(
                {"expectedOutput": expected_shape, "input": payload},
                ensure_ascii=False,
            )
        result = await agent.run(message)
        if not result.text:
            raise ValueError(f"{agent_name} returned an empty response; expected {expected_shape}")
        return result.text

    async def _call_foundry_tool(self, tool_name: str, arguments: dict[str, Any], source_hint: str) -> Any:
        """TODO: call a Foundry tool, MCP tool, Logic App, or API connector.

        If you implement app-owned Python tools with Agent Framework, use the
        official function-tool pattern:

            from typing import Annotated
            from agent_framework import tool
            from pydantic import Field

            @tool(approval_mode="never_require")
            def contoso_order_lookup(
                order_id: Annotated[str, Field(description="Order ID, e.g. CR-10432")],
            ) -> dict:
                # In a real project, call the approved order API here.
                ...

        Then attach the tool when creating the agent:

            agent = Agent(..., tools=[contoso_order_lookup])

        For this lab, tools can read from a Foundry IQ-backed source configured in
        the portal. In a real project, tools should front enterprise systems.
        """
        _ = (tool_name, arguments, source_hint)
        raise NotImplementedError(
            "TODO: call the registered Foundry tool here. "
            f"Tool: {tool_name}. {source_hint} Do not read repo CSV files at runtime."
        )

    @staticmethod
    def _validate_json_contract(raw: Any, model: type[TModel], source: str) -> TModel:
        """Validate an agent/tool response against a strict Pydantic contract."""
        if isinstance(raw, model):
            return raw
        if isinstance(raw, str):
            text = raw.strip()
            if text.startswith("```"):
                text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                decoder = json.JSONDecoder()
                for start, character in enumerate(text):
                    if character != "{":
                        continue
                    try:
                        candidate, _ = decoder.raw_decode(text[start:])
                    except json.JSONDecodeError:
                        continue
                    if isinstance(candidate, dict):
                        raw = candidate
                        break
                else:
                    raise ValueError(f"{source} did not return a JSON object: {raw}")
        try:
            return model.model_validate(raw)
        except Exception as exc:  # pragma: no cover - error message path
            raise ValueError(f"{source} returned invalid {model.__name__}: {raw}") from exc
