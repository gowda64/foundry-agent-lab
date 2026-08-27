from __future__ import annotations

from typing import Never

from agent_framework import (
    AgentResponseUpdate,
    Content,
    WorkflowBuilder,
    WorkflowContext,
    executor,
)
from agent_framework_devui import serve
from pydantic import BaseModel

from .iteration1_grounded_advisor import default_client
from .iteration2_first_workflow import (
    run_intake,
    run_policy,
    run_response_writer,
)
from .models import IntakeResult, PolicyFinding


class IntakeStage(BaseModel):
    complaint_text: str
    intake: IntakeResult


class PolicyStage(BaseModel):
    intake: IntakeResult
    policy: PolicyFinding


@executor(id="intake_agent")
async def intake_agent(
    complaint_text: str,
    ctx: WorkflowContext[IntakeStage],
) -> None:
    intake = await run_intake(complaint_text, default_client())
    await ctx.send_message(
        IntakeStage(complaint_text=complaint_text, intake=intake)
    )


@executor(id="policy_agent")
async def policy_agent(
    stage: IntakeStage,
    ctx: WorkflowContext[PolicyStage],
) -> None:
    policy = await run_policy(stage.intake, default_client())
    await ctx.send_message(PolicyStage(intake=stage.intake, policy=policy))


@executor(id="response_writer_agent")
async def response_writer_agent(
    stage: PolicyStage,
    ctx: WorkflowContext[Never, AgentResponseUpdate],
) -> None:
    final_reply = await run_response_writer(
        stage.intake,
        stage.policy,
        client=default_client(),
    )

    output_text = (
        "INTAKE JSON\n"
        f"{stage.intake.model_dump_json(indent=2)}\n\n"
        "POLICY JSON\n"
        f"{stage.policy.model_dump_json(indent=2)}\n\n"
        "FINAL REPLY\n"
        f"{final_reply}"
    )
    await ctx.yield_output(
        AgentResponseUpdate(
            contents=[Content.from_text(text=output_text)],
            role="assistant",
        )
    )


def build_iteration2_workflow():
    return (
        WorkflowBuilder(
            start_executor=intake_agent,
            name="Contoso Iteration 2 Workflow",
            description="Sequential Intake to Policy to Response Writer workflow",
        )
        .add_chain([intake_agent, policy_agent, response_writer_agent])
        .build()
    )


def main() -> None:
    workflow_instance = build_iteration2_workflow()
    serve(
        entities=[workflow_instance],
        host="127.0.0.1",
        port=8080,
        auto_open=True,
        instrumentation_enabled=True,
        auth_enabled=False,
    )


if __name__ == "__main__":
    main()