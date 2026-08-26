from __future__ import annotations

import json
from contextlib import AsyncExitStack
from typing import Any, Protocol, TypeVar

from agent_framework import Agent, MCPStreamableHTTPTool
from agent_framework.foundry import FoundryChatClient
from azure.identity import AzureCliCredential
from httpx import AsyncClient, Timeout
from pydantic import BaseModel

from .config import Settings
from .errors import require_configured
from .models import (
    ApprovalResult,
    HistoryFinding,
    IntakeResult,
    OrderDetails,
    PolicyFinding,
    Recommendation,
)


TModel = TypeVar("TModel", bound=BaseModel)
McpEndpoint = tuple[str, str]


class ContosoFoundryClient(Protocol):
    """Boundary between orchestration code and Foundry agents."""

    async def run_complaint_advisor(
        self,
        complaint_text: str,
    ) -> str: ...

    async def run_intake(
        self,
        complaint_text: str,
    ) -> IntakeResult: ...

    async def run_policy(
        self,
        intake: IntakeResult,
    ) -> PolicyFinding: ...

    async def write_response(
        self,
        intake: IntakeResult,
        policy_finding: PolicyFinding,
        order_details: OrderDetails | None = None,
        recommendation: Recommendation | None = None,
    ) -> str: ...

    async def lookup_order(
        self,
        order_id: str | None,
    ) -> OrderDetails: ...

    async def search_history(
        self,
        intake: IntakeResult,
        customer_id: str | None,
    ) -> HistoryFinding: ...

    async def resolve(
        self,
        intake: IntakeResult,
        order_details: OrderDetails,
        policy_finding: PolicyFinding,
        history: HistoryFinding,
    ) -> Recommendation: ...

    async def request_approval(
        self,
        recommendation: Recommendation,
        order_details: OrderDetails,
    ) -> ApprovalResult: ...


class FoundryAgentClient:
    """Microsoft Agent Framework adapter for the Contoso lab."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.project_endpoint = require_configured(
            settings.foundry_project_endpoint,
            "FOUNDRY_PROJECT_ENDPOINT",
        )

    async def run_complaint_advisor(
        self,
        complaint_text: str,
    ) -> str:
        raw = await self._run_agent(
            agent_name="Complaint Advisor",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="complaint_advisor.md",
            payload={
                "complaintText": complaint_text,
                "requiredSources": [
                    "returns-policy.md",
                    "tone-of-voice.md",
                ],
            },
            expected_shape=(
                "Plain text with STEP 1 - UNDERSTAND, "
                "STEP 2 - POLICY VERDICT, and "
                "STEP 3 - DRAFT REPLY."
            ),
            mcp_endpoints=(
                (
                    "returns_policy",
                    require_configured(
                        self.settings.returns_policy_mcp_endpoint,
                        "RETURNS_POLICY_MCP_ENDPOINT",
                    ),
                ),
                (
                    "tone_of_voice",
                    require_configured(
                        self.settings.tone_of_voice_mcp_endpoint,
                        "TONE_OF_VOICE_MCP_ENDPOINT",
                    ),
                ),
            ),
        )

        if not isinstance(raw, str):
            raise TypeError(
                "Complaint Advisor must return plain text"
            )

        return raw

    async def run_intake(
        self,
        complaint_text: str,
    ) -> IntakeResult:
        raw = await self._run_agent(
            agent_name="Intake Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="intake_agent.md",
            payload={"complaintText": complaint_text},
            expected_shape=(
                "IntakeResult JSON only; "
                "no markdown fences; no prose."
            ),
        )

        return self._validate_json_contract(
            raw,
            IntakeResult,
            "Intake Agent",
        )

    async def run_policy(
        self,
        intake: IntakeResult,
    ) -> PolicyFinding:
        raw = await self._run_agent(
            agent_name="Policy Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="policy_agent.md",
            payload={
                "category": intake.category,
                "summary": intake.summary,
                "requiredSource": "returns-policy.md",
            },
            expected_shape=(
                "PolicyFinding JSON only, with exact clause text "
                "retrieved from returns-policy.md."
            ),
            mcp_endpoints=(
                (
                    "returns_policy",
                    require_configured(
                        self.settings.returns_policy_mcp_endpoint,
                        "RETURNS_POLICY_MCP_ENDPOINT",
                    ),
                ),
            ),
        )

        return self._validate_json_contract(
            raw,
            PolicyFinding,
            "Policy Agent",
        )

    async def write_response(
        self,
        intake: IntakeResult,
        policy_finding: PolicyFinding,
        order_details: OrderDetails | None = None,
        recommendation: Recommendation | None = None,
    ) -> str:
        raw = await self._run_agent(
            agent_name="Response Writer Agent",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="response_writer_agent.md",
            payload={
                "intake": intake.model_dump(),
                "policyFinding": policy_finding.model_dump(),
                "orderDetails": (
                    order_details.model_dump()
                    if order_details
                    else None
                ),
                "recommendation": (
                    recommendation.model_dump()
                    if recommendation
                    else None
                ),
                "requiredSource": "tone-of-voice.md",
            },
            expected_shape=(
                "Plain customer-facing email text, "
                "120-180 words, with no internal references."
            ),
            mcp_endpoints=(
                (
                    "tone_of_voice",
                    require_configured(
                        self.settings.tone_of_voice_mcp_endpoint,
                        "TONE_OF_VOICE_MCP_ENDPOINT",
                    ),
                ),
            ),
        )

        if not isinstance(raw, str):
            raise TypeError(
                "Response Writer Agent must return plain text"
            )

        return raw

    async def lookup_order(
        self,
        order_id: str | None,
    ) -> OrderDetails:
        raw = await self._run_agent(
            agent_name="Order Lookup Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="order_lookup_agent.md",
            payload={"orderId": order_id},
            expected_shape=(
                "OrderDetails JSON only. Retrieve the order from "
                "the orders knowledge base. Never invent order data."
            ),
            mcp_endpoints=(
                (
                    "orders",
                    require_configured(
                        self.settings.orders_mcp_endpoint,
                        "ORDERS_MCP_ENDPOINT",
                    ),
                ),
            ),
        )

        return self._validate_json_contract(
            raw,
            OrderDetails,
            "Order Lookup Agent",
        )

    async def search_history(
        self,
        intake: IntakeResult,
        customer_id: str | None,
    ) -> HistoryFinding:
        raw = await self._run_agent(
            agent_name="History Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="history_agent.md",
            payload={
                "category": intake.category,
                "summary": intake.summary,
                "customerId": customer_id,
            },
            expected_shape=(
                "HistoryFinding JSON only. Return no more than "
                "three similar cases from the ticket history."
            ),
            mcp_endpoints=(
                (
                    "past_tickets",
                    require_configured(
                        self.settings.past_tickets_mcp_endpoint,
                        "PAST_TICKETS_MCP_ENDPOINT",
                    ),
                ),
            ),
        )

        return self._validate_json_contract(
            raw,
            HistoryFinding,
            "History Agent",
        )

    async def resolve(
        self,
        intake: IntakeResult,
        order_details: OrderDetails,
        policy_finding: PolicyFinding,
        history: HistoryFinding,
    ) -> Recommendation:
        raw = await self._run_agent(
            agent_name="Resolution Agent",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="resolution_agent.md",
            payload={
                "intake": intake.model_dump(),
                "orderDetails": order_details.model_dump(),
                "policyFinding": policy_finding.model_dump(),
                "history": history.model_dump(),
            },
            expected_shape=(
                "Recommendation JSON only. "
                "Never exceed policyFinding.maxAmount."
            ),
        )

        return self._validate_json_contract(
            raw,
            Recommendation,
            "Resolution Agent",
        )

    async def request_approval(
        self,
        recommendation: Recommendation,
        order_details: OrderDetails,
    ) -> ApprovalResult:
        raw = await self._call_foundry_tool(
            tool_name="human-approval",
            arguments={
                "recommendation": recommendation.model_dump(),
                "orderDetails": order_details.model_dump(),
            },
            source_hint=(
                "Wire this to a Logic App, Teams approval, "
                "or equivalent Foundry tool."
            ),
        )

        return self._validate_json_contract(
            raw,
            ApprovalResult,
            "Human Approval Tool",
        )

    async def _run_agent(
        self,
        agent_name: str,
        model_deployment: str,
        instructions_file: str,
        payload: dict[str, Any],
        expected_shape: str,
        mcp_endpoints: tuple[McpEndpoint, ...] = (),
    ) -> str:
        instructions_path = (
            self.settings.prompts_dir / instructions_file
        )

        if not instructions_path.is_file():
            raise FileNotFoundError(
                f"Prompt file was not found: {instructions_path}"
            )

        instructions = instructions_path.read_text(
            encoding="utf-8"
        )

        credential = AzureCliCredential()

        client = FoundryChatClient(
            project_endpoint=self.project_endpoint,
            model=model_deployment,
            credential=credential,
        )

        agent = Agent(
            client=client,
            name=agent_name,
            instructions=instructions,
        )

        message = json.dumps(
            {
                "task": agent_name,
                "expectedOutput": expected_shape,
                "input": payload,
            },
            ensure_ascii=False,
        )

        if not mcp_endpoints:
            result = await agent.run(message)
            return self._extract_response_text(
                result.text,
                agent_name,
            )

        search_token = credential.get_token(
            "https://search.azure.com/.default"
        ).token

        async with AsyncExitStack() as stack:
            tools: list[MCPStreamableHTTPTool] = []

            for label, endpoint in mcp_endpoints:
                http_client = await stack.enter_async_context(
                    AsyncClient(
                        headers={
                            "Authorization": (
                                f"Bearer {search_token}"
                            )
                        },
                        follow_redirects=True,
                        timeout=Timeout(
                            timeout=120.0,
                            read=300.0,
                        ),
                    )
                )

                mcp_tool = MCPStreamableHTTPTool(
                    name=label,
                    description=(
                        "Retrieve grounded information from "
                        f"the {label.replace('_', ' ')} "
                        "knowledge base."
                    ),
                    url=endpoint,
                    tool_name_prefix=label,
                    allowed_tools=["knowledge_base_retrieve"],
                    approval_mode="never_require",
                    load_prompts=False,
                    request_timeout=120,
                    http_client=http_client,
                )

                await stack.enter_async_context(mcp_tool)
                tools.append(mcp_tool)

            result = await agent.run(
                message,
                tools=tools,
            )

        return self._extract_response_text(
            result.text,
            agent_name,
        )

    async def _call_foundry_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        source_hint: str,
    ) -> Any:
        _ = arguments

        raise NotImplementedError(
            "TODO: call the registered Foundry tool here. "
            f"Tool: {tool_name}. {source_hint}"
        )

    @staticmethod
    def _extract_response_text(
        text: str | None,
        source: str,
    ) -> str:
        if not text or not text.strip():
            raise ValueError(
                f"{source} returned an empty response"
            )

        cleaned = text.strip()

        if cleaned.startswith("```") and cleaned.endswith("```"):
            lines = cleaned.splitlines()

            if len(lines) >= 3:
                cleaned = "\n".join(lines[1:-1]).strip()

        return cleaned

    @staticmethod
    def _validate_json_contract(
        raw: Any,
        model: type[TModel],
        source: str,
    ) -> TModel:
        if isinstance(raw, model):
            return raw

        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{source} returned invalid JSON: {raw}"
                ) from exc

        try:
            return model.model_validate(raw)
        except Exception as exc:
            raise ValueError(
                f"{source} returned invalid "
                f"{model.__name__}: {raw}"
            ) from exc