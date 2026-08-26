from __future__ import annotations

from dataclasses import dataclass
from typing import Never

from agent_framework import Executor, Workflow, WorkflowBuilder, WorkflowContext, handler

from .foundry_client import ContosoFoundryClient
from .iteration1_grounded_advisor import default_client
from .iteration2_first_workflow import run_intake, run_policy, run_response_writer
from .iteration3_full_system import (
    approval_required,
    run_history,
    run_order_lookup,
    run_resolution,
)
from .models import HistoryFinding, IntakeResult, OrderDetails, PolicyFinding, Recommendation


@dataclass(frozen=True)
class ComplaintContext:
    complaint_text: str
    intake: IntakeResult


@dataclass(frozen=True)
class SpecialistFinding:
    intake: IntakeResult
    order_details: OrderDetails | None = None
    policy_finding: PolicyFinding | None = None
    history: HistoryFinding | None = None


@dataclass(frozen=True)
class ResolutionContext:
    intake: IntakeResult
    order_details: OrderDetails
    policy_finding: PolicyFinding
    history: HistoryFinding
    recommendation: Recommendation | None = None


class IntakeExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="intake")
        self.client = client

    @handler
    async def process(self, complaint_text: str, ctx: WorkflowContext[ComplaintContext]) -> None:
        intake = await run_intake(complaint_text, self.client)
        await ctx.send_message(ComplaintContext(complaint_text=complaint_text, intake=intake))


class OrderLookupExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="order-lookup")
        self.client = client

    @handler
    async def process(self, data: ComplaintContext, ctx: WorkflowContext[SpecialistFinding]) -> None:
        order_details = await run_order_lookup(data.intake, self.client)
        await ctx.send_message(SpecialistFinding(intake=data.intake, order_details=order_details))


class PolicyExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="policy")
        self.client = client

    @handler
    async def process(self, data: ComplaintContext, ctx: WorkflowContext[SpecialistFinding]) -> None:
        policy_finding = await run_policy(data.intake, self.client)
        await ctx.send_message(SpecialistFinding(intake=data.intake, policy_finding=policy_finding))


class HistoryExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="history")
        self.client = client

    @handler
    async def process(self, data: ComplaintContext, ctx: WorkflowContext[SpecialistFinding]) -> None:
        history = await run_history(data.intake, data.complaint_text, self.client)
        await ctx.send_message(SpecialistFinding(intake=data.intake, history=history))


class ResolutionExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="resolution")
        self.client = client

    @handler
    async def process(self, findings: list[SpecialistFinding], ctx: WorkflowContext[ResolutionContext]) -> None:
        order_details = next((item.order_details for item in findings if item.order_details), None)
        policy_finding = next((item.policy_finding for item in findings if item.policy_finding), None)
        history = next((item.history for item in findings if item.history), None)
        if order_details is None or policy_finding is None or history is None:
            raise ValueError("The specialist fan-in did not receive all three required findings")

        intake = findings[0].intake
        recommendation = await run_resolution(
            intake,
            order_details,
            policy_finding,
            history,
            self.client,
        )
        await ctx.send_message(
            ResolutionContext(
                intake=intake,
                order_details=order_details,
                policy_finding=policy_finding,
                history=history,
                recommendation=recommendation,
            )
        )

class ApprovalGateExecutor(Executor):
    def __init__(self) -> None:
        super().__init__(id="approval-gate")

    @handler
    async def process(self, data: ResolutionContext, ctx: WorkflowContext[ResolutionContext, str]) -> None:
        recommendation = data.recommendation
        if recommendation is None:
            raise ValueError("Resolution Agent did not produce a recommendation")
        if approval_required(data.intake, data.policy_finding, recommendation):
            await ctx.yield_output("HUMAN_APPROVAL_REQUIRED\n\n" + recommendation.model_dump_json(indent=2))
            return
        await ctx.send_message(data)


class ResponseWriterExecutor(Executor):
    def __init__(self, client: ContosoFoundryClient) -> None:
        super().__init__(id="response-writer")
        self.client = client

    @handler
    async def process(self, data: ResolutionContext, ctx: WorkflowContext[Never, str]) -> None:
        if data.recommendation is None:
            raise ValueError("Resolution Agent did not produce a recommendation")
        reply = await run_response_writer(
            data.intake,
            data.policy_finding,
            data.order_details,
            data.recommendation,
            self.client,
        )
        await ctx.yield_output(reply)


def build_iteration3_workflow(client: ContosoFoundryClient | None = None) -> Workflow:
    active_client = client or default_client()
    intake = IntakeExecutor(active_client)
    order_lookup = OrderLookupExecutor(active_client)
    policy = PolicyExecutor(active_client)
    history = HistoryExecutor(active_client)
    resolution = ResolutionExecutor(active_client)
    approval_gate = ApprovalGateExecutor()
    response_writer = ResponseWriterExecutor(active_client)

    return (
        WorkflowBuilder(
            name="contoso-complaint-resolution-v3",
            description="Intake, concurrent evidence gathering, resolution, approval gate, and response writing.",
            start_executor=intake,
            output_from=[approval_gate, response_writer],
        )
        .add_fan_out_edges(intake, [order_lookup, policy, history])
        .add_fan_in_edges([order_lookup, policy, history], resolution)
        .add_edge(resolution, approval_gate)
        .add_edge(approval_gate, response_writer)
        .build()
    )