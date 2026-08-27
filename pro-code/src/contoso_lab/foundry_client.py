from __future__ import annotations
from agent_framework import Agent, MCPStreamableHTTPTool
from agent_framework.foundry import FoundryChatClient
from azure.identity import AzureCliCredential

import json
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from .config import Settings
from .errors import FoundryConfigurationError, require_configured
from .models import ApprovalResult, HistoryFinding, IntakeResult, OrderDetails, PolicyFinding, Recommendation

TModel = TypeVar("TModel", bound=BaseModel)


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
            expected_shape=(
    "IntakeResult JSON only; no markdown fences; no prose. The summary must "
    "preserve every explicit monetary amount, delivery date, elapsed-day value, "
    "and test-time date/window stated in the complaint while remaining within "
    "25 words. These facts are required by downstream policy evaluation."
),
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
            expected_shape=(
                "PolicyFinding JSON only. The remedy field must contain exactly one "
                "value from: refund, replacement, repair, store_credit, exchange, none. "
                "Never combine alternatives with |, /, commas, or 'or'. Select the remedy "
                "requested by the customer when policy permits it. Include exact clause text."
            ),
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
        selected_remedy = self._selected_remedy(policy_finding, recommendation)
        known_amount = (
            recommendation.refundAmount
            if recommendation is not None
            and selected_remedy == "refund"
            and recommendation.refundAmount > 0
            else policy_finding.maxAmount
            if recommendation is None and policy_finding.maxAmount > 0
            else None
        )
        payload = {
                "intake": intake.model_dump(),
                "policyFinding": policy_finding.model_dump(),
                "bindingDecision": {
                    "selectedRemedy": selected_remedy,
                    "knownAmount": known_amount,
                    "alternativeRemediesAllowed": False,
                    "customerActionRequired": None,
                    "followUpProcess": None,
                    "customerVisibleRefundTiming": (
                        "After the refund is finalized, it will be issued to the original "
                        "payment method within 5 business days."
                        if selected_remedy == "refund"
                        else None
                    ),
                },
                "orderDetails": order_details.model_dump() if order_details else None,
                "recommendation": recommendation.model_dump() if recommendation else None,
                "knowledgeBase": self.knowledge_base,
                "requiredSource": "tone-of-voice.md",
            }
        expected_shape = (
                "Plain customer-facing email text, 120-180 words, no internal references. "
                "Present only the single remedy in bindingDecision.selectedRemedy. Do not offer "
                "alternative remedies. When no exact amount is available in the supplied "
                "objects, do not invent one; state that the amount must be confirmed. "
                "Do not claim any action is complete. The input.bindingDecision object is "
                "authoritative. Mention only its selectedRemedy. If "
                "alternativeRemediesAllowed is false, do not offer or mention alternatives. "
                "When customerVisibleRefundTiming is not null, use it verbatim. When it is "
                "null, do not mention a processing or completion timeframe unless another "
                "supplied fact explicitly supports one. Never mention manager approval, "
                "approval thresholds, or internal routing, and never tell the customer to "
                "wait for approval. Never include policy quotations, clause numbers, or phrases such as "
                "'as stated in our policy' in the customer-facing response. "
                "If no customer name is supplied, use 'Hello' or 'Hi there'; never emit "
                "a placeholder such as '[Customer Name]' or '[Customer's First Name]'. "
                "Do not invent follow-up, review, confirmation, or contact timeframes. "
                "Do not claim the customer may keep or discard an item, and do not promise "
                "notifications or status updates unless supplied in the input. Do not invent "
                "return instructions, packaging requirements, shipping steps, receipt "
                "conditions, collection methods, or replacement logistics. The bindingDecision "
                "supplies no customerActionRequired or followUpProcess, so do not ask the customer "
                "to reply, confirm, contact support, or take any other action, and do not promise "
                "guidance or next steps. End after clearly stating the selected remedy and any "
                "supported timing. The final response must contain between "
                "120 and 180 words; count before returning it. "
            )
        raw = await self._run_agent(
            agent_name="Response Writer Agent",
            model_deployment=self.settings.large_model_deployment,
            instructions_file="response_writer_agent.md",
            payload=payload,
            expected_shape=expected_shape,
        )
        if not isinstance(raw, str):
            raise TypeError("Response Writer Agent must return plain text")

        violations = self._reply_violations(raw)
        if violations:
            revision_payload = {
                **payload,
                "rejectedDraft": raw,
                "requiredCorrections": violations,
            }
            raw = await self._run_agent(
                agent_name="Response Writer Agent",
                model_deployment=self.settings.large_model_deployment,
                instructions_file="response_writer_agent.md",
                payload=revision_payload,
                expected_shape=(
                    f"{expected_shape} Rewrite rejectedDraft and remove every item in "
                    "requiredCorrections. Do not replace them with equivalent process, "
                    "contact, customer-action, or transaction-status claims."
                ),
            )
            if not isinstance(raw, str):
                raise TypeError("Response Writer Agent must return plain text")
            remaining = self._reply_violations(raw)
            if remaining:
                raise ValueError(
                    "Response Writer Agent returned unsupported customer guidance after "
                    f"revision: {', '.join(remaining)}"
                )
        return raw

    @staticmethod
    def _selected_remedy(
        policy_finding: PolicyFinding,
        recommendation: Recommendation | None,
    ) -> str:
        if recommendation is None:
            return policy_finding.remedy
        return {
            "replace": "replacement",
            "decline": "none",
            "escalate": "none",
        }.get(recommendation.action, recommendation.action)

    @staticmethod
    def _reply_violations(reply: str) -> list[str]:
        prohibited = {
            "unsupported no-action claim": (
                "nothing further",
                "nothing else you need",
                "do not need to do",
                "don't need to do",
            ),
            "unsupported contact instruction": (
                "reply to",
                "reach out",
                "contact support",
                "let us know",
            ),
            "unsupported transaction-status claim": (
                "will be processed",
                "we will process",
                "we'll process",
                "has been processed",
                "is being processed",
            ),
        }
        normalized = reply.casefold()
        return [
            label
            for label, phrases in prohibited.items()
            if any(phrase in normalized for phrase in phrases)
        ]

    async def lookup_order(self, order_id: str | None) -> OrderDetails:
        """Run the Order Lookup Agent against the Foundry IQ order source."""
        if order_id is None:
            return OrderDetails(
                orderId=None,
                customerId=None,
                customer=None,
                item=None,
                amount=None,
                orderDate=None,
                deliveryDate=None,
                status=None,
                paymentMethod=None,
                daysSinceDelivery=None,
                found=False,
            )

        await self._require_knowledge_source(
            "orders.csv",
            [f"{order_id} orders.csv", f'order "{order_id}"'],
        )
        raw = await self._run_agent(
            agent_name="Order Lookup Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="order_lookup_agent.md",
            payload={
                "orderId": order_id,
                "knowledgeBase": self.knowledge_base,
                "requiredSource": "orders.csv",
            },
            expected_shape=(
                f"OrderDetails JSON only. Call knowledge_base_retrieve with an exact query for "
                f"order ID {order_id} in orders.csv. Use only the exact matching row. If the "
                "first retrieval does not contain that ID, retry once with the quoted order ID "
                "and source name before returning found:false."
            ),
        )
        return self._validate_json_contract(raw, OrderDetails, "Order Lookup Tool")

    async def search_history(self, intake: IntakeResult, customer_id: str | None) -> HistoryFinding:
        """Run the History Agent against the Foundry IQ ticket source."""
        await self._require_knowledge_source(
            "past-tickets.csv",
            [
                f"past-tickets.csv {intake.category}",
                f"ticket history {intake.productMentioned or intake.category}",
            ],
        )
        raw = await self._run_agent(
            agent_name="History Agent",
            model_deployment=self.settings.small_model_deployment,
            instructions_file="history_agent.md",
            payload={
                "category": intake.category,
                "summary": intake.summary,
                "customerId": customer_id,
                "knowledgeBase": self.knowledge_base,
                "requiredSource": "past-tickets.csv",
            },
            expected_shape="HistoryFinding JSON only. Use only matching rows from past-tickets.csv.",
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
        """Run an Agent Framework agent with optional Foundry IQ grounding."""
        instructions = (self.settings.prompts_dir / instructions_file).read_text(
            encoding="utf-8"
        )
        if "knowledgeBase" in payload:
            instructions += """

MANDATORY RUNTIME GROUNDING:
Call the connected `knowledge_base_retrieve` tool before answering.
Treat retrieved content as the only authority for policy and tone guidance.
Never answer policy questions from model knowledge or assumptions.
Every clause number, quotation, threshold, deadline, evidence requirement,
and operational detail must match retrieved content exactly.
If a required detail cannot be verified, return:
POLICY_UNCLEAR: <precisely what could not be verified>
Do not claim that a refund, replacement, approval, or other transaction has
already been arranged, processed, or completed.
Tone-guide examples demonstrate writing style only and are not evidence that
an action occurred. Do not invent response deadlines, return instructions,
amounts, or processing conditions.
For the Complaint Advisor draft, eligibility is not a completed transaction.
Use language such as "we can offer a full refund" rather than "I have set up"
or "I have processed" a refund. This application has no transaction tool.
"No return shipping cost" means the customer must not pay return postage; it
does not mean the customer may keep or discard the item.
When approval status is unknown, describe clause 9.1 conditionally:
"Once approved, the refund is issued to the original payment method within
5 business days." Never imply approval has already occurred.
When the exact amount is unavailable, do not state or invent an exact amount.
If mentioning photographic evidence, quote clause 3.2 exactly and do not describe
photos as optional or essential when the order value is unknown.
Quote the exact text of every approval clause used. When order value is unknown,
state that approval status cannot be determined until the refund amount is verified.
Do not vaguely reference "other section 5 conditions"; identify only conditions
supported by the complaint and retrieved facts.
Do not convert safeguards into requirements. In particular, clause 3.2 does not
require photographic evidence for items over $100. It only permits evidence to be
requested and prohibits that request from delaying remedies under $100.
Do not mention photographic evidence in the customer draft unless the retrieved
policy explicitly requires it for the known facts.
When stating refund timing, use the exact condition "within 5 business days of
approval." Never substitute "once processed."
If an approval clause is cited, include its exact retrieved text in STEP 2.
The only supported return-shipping fact in clause 3.1 is that the customer
pays no return shipping cost. Do not promise a return label, collection,
carrier, shipping method, delivery timeframe, or whether return is required.
Do not convert tiered policy thresholds into an if/otherwise choice. A remedy
with a minimum threshold applies only when that threshold is verified.
For late-delivery complaints without a promised delivery date or order lookup,
do not state that any remedy will be provided. Ask for the order ID in exactly
one clarifying question and say the available remedy will be confirmed after
the delivery details are verified.
If POLICY_UNCLEAR is required, output the precise POLICY_UNCLEAR line in
STEP 2 and stop immediately. Do not produce STEP 3 or a draft reply.
For a missing order ID, ask exactly one question in the entire response;
do not repeat that question elsewhere. Never promise a response or review
timeframe unless it is explicitly present in retrieved policy.
Do not infer ineligibility merely because no product defect is alleged. Check
all retrieved eligibility paths, including standard returns. If a potentially
applicable clause depends on a missing fact such as delivery date, output
POLICY_UNCLEAR for that missing fact and stop. Do not cite clauses whose
preconditions are not established by the complaint.Do not invent component-level remedies or valuations for products sold as a
bundle or set. If the customer requests repair, replacement, or refund for only
part of a bundle and the retrieved policy does not explicitly define partial
bundle remedies, output:
POLICY_UNCLEAR: The policy does not specify whether individual components of
a bundle can be repaired, replaced, or refunded separately.
Then stop without producing STEP 3.
When a customer explicitly requests a refund destination or method that is not
listed in the retrieved policy, output:
POLICY_UNCLEAR: The policy does not address the requested refund method.
Do not deny the request, substitute the original payment method or store credit,
or draft a reply. Stop immediately after the POLICY_UNCLEAR line.
"""
        message = json.dumps(
            {
                "task": agent_name,
                "expectedOutput": expected_shape,
                "input": payload,
            }
        )

        credential = AzureCliCredential()
        client = FoundryChatClient(
            project_endpoint=self.project_endpoint,
            model=model_deployment,
            credential=credential,
        )

        if "knowledgeBase" not in payload:
            agent = Agent(
                client=client,
                name=agent_name,
                instructions=instructions,
            )
            result = await agent.run(message)
            return self._response_text(result)

        mcp_endpoint = require_configured(
            self.settings.foundry_iq_mcp_endpoint,
            "FOUNDRY_IQ_MCP_ENDPOINT",
        )

        def search_headers(_: dict[str, Any]) -> dict[str, str]:
            token = credential.get_token("https://search.azure.com/.default")
            return {"Authorization": f"Bearer {token.token}"}

        async with MCPStreamableHTTPTool(
            name="contoso-retail-knowledge",
            url=mcp_endpoint,
            approval_mode="never_require",
            allowed_tools=["knowledge_base_retrieve"],
            load_prompts=False,
            header_provider=search_headers,
        ) as knowledge_tool:
            agent = Agent(
                client=client,
                name=agent_name,
                instructions=instructions,
                tools=[knowledge_tool],
            )
            result = await agent.run(message)

        return self._response_text(result)

    @staticmethod
    def _response_text(result: Any) -> str:
        completed_text = []
        raw_updates = getattr(result, "raw_representation", None) or []
        if not isinstance(raw_updates, list):
            raw_updates = [raw_updates]
        for raw_update in raw_updates:
            event = getattr(raw_update, "raw_representation", None)
            if (
                getattr(event, "type", None) == "response.output_text.done"
                and getattr(event, "text", None)
            ):
                completed_text.append(event.text)
        if completed_text:
            return "\n".join(completed_text)

        messages = getattr(result, "messages", None)
        if not messages:
            return result.text
        return "\n".join(message.text for message in messages if message.text)

    async def _require_knowledge_source(
        self,
        source_name: str,
        queries: list[str],
    ) -> None:
        """Verify that Foundry IQ retrieval cites a required source."""
        mcp_endpoint = require_configured(
            self.settings.foundry_iq_mcp_endpoint,
            "FOUNDRY_IQ_MCP_ENDPOINT",
        )
        credential = AzureCliCredential()

        def search_headers(_: dict[str, Any]) -> dict[str, str]:
            token = credential.get_token("https://search.azure.com/.default")
            return {"Authorization": f"Bearer {token.token}"}

        try:
            async with MCPStreamableHTTPTool(
                name="contoso-retail-knowledge",
                url=mcp_endpoint,
                approval_mode="never_require",
                allowed_tools=["knowledge_base_retrieve"],
                load_prompts=False,
                header_provider=search_headers,
            ) as knowledge_tool:
                contents = await knowledge_tool.call_tool(
                    "knowledge_base_retrieve",
                    queries=queries[:3],
                )
        finally:
            credential.close()

        if isinstance(contents, str):
            result_text = contents
        else:
            result_text = "\n".join(content.text or "" for content in contents)

        if source_name.casefold() not in result_text.casefold():
            raise FoundryConfigurationError(
                f"{source_name} is not retrievable from the configured Foundry IQ "
                "knowledge base. Add that seed file to the knowledge source and "
                "rebuild the knowledge base before running Iteration 3."
            )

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
            raw = json.loads(raw)
        try:
            return model.model_validate(raw)
        except Exception as exc:  # pragma: no cover - error message path
            raise ValueError(f"{source} returned invalid {model.__name__}: {raw}") from exc
