from __future__ import annotations

import json
from typing import Literal, Never

from agent_framework import (
    AgentResponseUpdate,
    Content,
    Executor,
    WorkflowBuilder,
    WorkflowContext,
    executor,
    handler,
    response_handler,
)
from agent_framework_devui import serve
from pydantic import BaseModel

from .iteration1_grounded_advisor import default_client
from .iteration2_first_workflow import run_intake, run_policy, run_response_writer
from .iteration3_full_system import (
    approval_required,
    run_history,
    run_order_lookup,
    run_resolution,
)
from .models import (
    ApprovalResult,
    HistoryFinding,
    IntakeResult,
    OrderDetails,
    PolicyFinding,
    Recommendation,
)


class IntakeStage(BaseModel):
    complaint_text: str
    intake: IntakeResult


class ParallelFinding(BaseModel):
    source: Literal["order", "policy", "history"]
    intake_stage: IntakeStage
    order_details: OrderDetails | None = None
    policy_finding: PolicyFinding | None = None
    history: HistoryFinding | None = None


class ResolutionStage(BaseModel):
    intake_stage: IntakeStage
    order_details: OrderDetails
    policy_finding: PolicyFinding
    history: HistoryFinding
    recommendation: Recommendation
    approval: ApprovalResult | None = None


class ApprovalRequest(BaseModel):
    prompt: str
    stage: ResolutionStage


def parse_approval_response(value: str) -> ApprovalResult:
    normalized = value.strip()
    if normalized.startswith("{"):
        return ApprovalResult.model_validate(json.loads(normalized))

    parts = normalized.casefold().replace(":", " ").split()
    if not parts or parts[0] not in {"approve", "reject", "modify"}:
        raise ValueError("Enter approve, reject, or modify followed by an amount")
    if parts[0] == "modify":
        if len(parts) != 2:
            raise ValueError("Enter modify followed by the approved refund amount")
        return ApprovalResult(decision="modify", refundAmount=float(parts[1]))
    return ApprovalResult(decision=parts[0])


@executor(id="intake_agent")
async def intake_agent(
    complaint_text: str,
    ctx: WorkflowContext[IntakeStage],
) -> None:
    intake = await run_intake(complaint_text, default_client())
    await ctx.send_message(
        IntakeStage(complaint_text=complaint_text, intake=intake)
    )


@executor(id="order_lookup")
async def order_lookup(
    stage: IntakeStage,
    ctx: WorkflowContext[ParallelFinding],
) -> None:
    order_details = await run_order_lookup(stage.intake, default_client())
    await ctx.send_message(
        ParallelFinding(
            source="order",
            intake_stage=stage,
            order_details=order_details,
        )
    )


@executor(id="policy_agent")
async def policy_agent(
    stage: IntakeStage,
    ctx: WorkflowContext[ParallelFinding],
) -> None:
    policy_finding = await run_policy(stage.intake, default_client())
    await ctx.send_message(
        ParallelFinding(
            source="policy",
            intake_stage=stage,
            policy_finding=policy_finding,
        )
    )


@executor(id="history_agent")
async def history_agent(
    stage: IntakeStage,
    ctx: WorkflowContext[ParallelFinding],
) -> None:
    history = await run_history(
        stage.intake,
        stage.complaint_text,
        default_client(),
    )
    await ctx.send_message(
        ParallelFinding(
            source="history",
            intake_stage=stage,
            history=history,
        )
    )


@executor(id="resolution_agent")
async def resolution_agent(
    findings: list[ParallelFinding],
    ctx: WorkflowContext[ResolutionStage],
) -> None:
    by_source = {finding.source: finding for finding in findings}
    intake_stage = findings[0].intake_stage
    order_details = by_source["order"].order_details
    policy_finding = by_source["policy"].policy_finding
    history = by_source["history"].history
    if order_details is None or policy_finding is None or history is None:
        raise ValueError("Iteration 3 fan-in did not receive all required findings")

    recommendation = await run_resolution(
        intake_stage.intake,
        order_details,
        policy_finding,
        history,
        default_client(),
    )
    await ctx.send_message(
        ResolutionStage(
            intake_stage=intake_stage,
            order_details=order_details,
            policy_finding=policy_finding,
            history=history,
            recommendation=recommendation,
        )
    )


class HumanApprovalExecutor(Executor):
    @handler
    async def review(
        self,
        stage: ResolutionStage,
        ctx: WorkflowContext[ResolutionStage],
    ) -> None:
        if not approval_required(
            stage.intake_stage.intake,
            stage.policy_finding,
            stage.recommendation,
        ):
            await ctx.send_message(stage)
            return

        await ctx.request_info(
            ApprovalRequest(
                prompt=(
                    f"Review {stage.recommendation.action} for "
                    f"${stage.recommendation.refundAmount:.2f} on order "
                    f"{stage.order_details.orderId}. Enter approve, reject, "
                    "or modify followed by an amount."
                ),
                stage=stage,
            ),
            str,
        )

    @response_handler(
        request=ApprovalRequest,
        response=str,
        output=ResolutionStage,
    )
    async def apply_decision(
        self,
        request,
        response,
        ctx,
    ) -> None:
        approval = parse_approval_response(response)
        recommendation = request.stage.recommendation
        if approval.decision == "reject":
            recommendation = recommendation.model_copy(
                update={
                    "action": "decline",
                    "refundAmount": 0,
                    "requiresApproval": False,
                }
            )
        elif approval.decision == "modify":
            amount = (
            approval.refundAmount
            if approval.refundAmount is not None
                else recommendation.refundAmount
            )
            if amount > request.stage.policy_finding.maxAmount:
                raise ValueError("Approved refund cannot exceed the policy maximum")
            recommendation = recommendation.model_copy(
                update={"refundAmount": amount, "requiresApproval": False}
            )
        else:
            recommendation = recommendation.model_copy(
                update={"requiresApproval": False}
            )

        await ctx.send_message(
            request.stage.model_copy(
                update={"recommendation": recommendation, "approval": approval}
            )
        )


human_approval = HumanApprovalExecutor(id="human_approval")


@executor(id="response_writer_agent")
async def response_writer_agent(
    stage: ResolutionStage,
    ctx: WorkflowContext[Never, AgentResponseUpdate],
) -> None:
    final_reply = await run_response_writer(
        stage.intake_stage.intake,
        stage.policy_finding,
        stage.order_details,
        stage.recommendation,
        default_client(),
    )
    output_text = (
        "ORDER DETAILS\n"
        f"{stage.order_details.model_dump_json(indent=2)}\n\n"
        "POLICY FINDING\n"
        f"{stage.policy_finding.model_dump_json(indent=2)}\n\n"
        "HISTORY FINDING\n"
        f"{stage.history.model_dump_json(indent=2)}\n\n"
        "RECOMMENDATION\n"
        f"{stage.recommendation.model_dump_json(indent=2)}\n\n"
        "APPROVAL\n"
        f"{stage.approval.model_dump_json(indent=2) if stage.approval else 'Not required'}\n\n"
        "FINAL REPLY\n"
        f"{final_reply}"
    )
    await ctx.yield_output(
        AgentResponseUpdate(
            contents=[Content.from_text(text=output_text)],
            role="assistant",
        )
    )


def build_iteration3_workflow():
    parallel_executors = [order_lookup, policy_agent, history_agent]
    return (
        WorkflowBuilder(
            start_executor=intake_agent,
            name="Contoso Iteration 3 Full System",
            description=(
                "Parallel order, policy, and history analysis with resolution "
                "and human approval"
            ),
        )
        .add_fan_out_edges(intake_agent, parallel_executors)
        .add_fan_in_edges(parallel_executors, resolution_agent)
        .add_edge(resolution_agent, human_approval)
        .add_edge(human_approval, response_writer_agent)
        .build()
    )


def main() -> None:
    serve(
        entities=[build_iteration3_workflow()],
        host="127.0.0.1",
        port=8080,
        auto_open=True,
        instrumentation_enabled=True,
        auth_enabled=False,
    )


if __name__ == "__main__":
    main()