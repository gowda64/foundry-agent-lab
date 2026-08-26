from __future__ import annotations

import asyncio
from typing import Any

import gradio as gr

from .iteration1_grounded_advisor import default_client, run_iteration1
from .iteration2_first_workflow import (
    run_intake,
    run_policy,
    run_response_writer,
)
from .iteration3_full_system import (
    approval_required,
    run_history,
    run_order_lookup,
    run_resolution,
)


def hidden_button(label: str) -> gr.Button:
    return gr.Button(label, visible=False)


def visible_button(label: str, variant: str) -> gr.Button:
    return gr.Button(label, visible=True, variant=variant)


def model_data(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return value


async def run_workflow(
    complaint: str,
    iteration: str,
):
    complaint = complaint.strip()

    if not complaint:
        yield (
            "❌ Enter a customer complaint.",
            {},
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )
        return

    client = default_client()
    details: dict[str, Any] = {}
    stages = ["✅ Complaint received"]

    yield (
        "\n\n".join(stages),
        details,
        "",
        {},
        hidden_button("Approve"),
        hidden_button("Reject"),
    )

    try:
        if iteration == "Iteration 1 — Grounded Advisor":
            stages.append("⏳ Running grounded Complaint Advisor")

            yield (
                "\n\n".join(stages),
                details,
                "",
                {},
                hidden_button("Approve"),
                hidden_button("Reject"),
            )

            response = await run_iteration1(
                complaint,
                client=client,
            )

            stages[-1] = "✅ Grounded Complaint Advisor completed"

            yield (
                "\n\n".join(stages),
                details,
                response,
                {},
                hidden_button("Approve"),
                hidden_button("Reject"),
            )
            return

        stages.append("⏳ Intake Agent is analysing the complaint")

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

        intake = await run_intake(complaint, client)
        details["intake"] = model_data(intake)
        stages[-1] = "✅ Intake Agent completed"

        stages.append("⏳ Policy Agent is retrieving policy")

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

        policy = await run_policy(intake, client)
        details["policy"] = model_data(policy)
        stages[-1] = "✅ Policy Agent completed"

        if iteration == "Iteration 2 — Specialist Workflow":
            stages.append("⏳ Response Writer is drafting the reply")

            yield (
                "\n\n".join(stages),
                details,
                "",
                {},
                hidden_button("Approve"),
                hidden_button("Reject"),
            )

            response = await run_response_writer(
                intake,
                policy,
                client=client,
            )

            stages[-1] = "✅ Response Writer completed"

            yield (
                "\n\n".join(stages),
                details,
                response,
                {},
                hidden_button("Approve"),
                hidden_button("Reject"),
            )
            return

        stages.append(
            "⏳ Running Order Lookup and History Agents"
        )

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

        order_details, history = await asyncio.gather(
            run_order_lookup(intake, client),
            run_history(intake, complaint, client),
        )

        details["order"] = model_data(order_details)
        details["history"] = model_data(history)
        stages[-1] = "✅ Order Lookup and History Agents completed"

        stages.append("⏳ Resolution Agent is deciding the remedy")

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

        recommendation = await run_resolution(
            intake,
            order_details,
            policy,
            history,
            client,
        )

        details["recommendation"] = model_data(
            recommendation
        )
        stages[-1] = "✅ Resolution Agent completed"

        if approval_required(
            intake,
            policy,
            recommendation,
        ):
            stages.append(
                "⏸️ Human approval required — choose Approve or Reject"
            )

            workflow_state = {
                "complaint": complaint,
                "intake": intake,
                "policy": policy,
                "order": order_details,
                "history": history,
                "recommendation": recommendation,
                "stages": stages,
            }

            yield (
                "\n\n".join(stages),
                details,
                "",
                workflow_state,
                visible_button("Approve", "primary"),
                visible_button("Reject", "stop"),
            )
            return

        stages.append("⏳ Response Writer is drafting the reply")

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

        response = await run_response_writer(
            intake,
            policy,
            order_details,
            recommendation,
            client,
        )

        stages[-1] = "✅ Response Writer completed"

        yield (
            "\n\n".join(stages),
            details,
            response,
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

    except Exception as exc:
        stages.append(f"❌ Workflow failed: {exc}")

        yield (
            "\n\n".join(stages),
            details,
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )


async def complete_approval(
    workflow_state: dict[str, Any],
    approved: bool,
):
    if not workflow_state:
        return (
            "❌ No workflow is waiting for approval.",
            {},
            "",
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

    stages = list(workflow_state["stages"])
    recommendation = workflow_state["recommendation"]

    if approved:
        stages[-1] = "✅ Recommendation approved"
        recommendation = recommendation.model_copy(
            update={"requiresApproval": False}
        )
    else:
        stages[-1] = "❌ Recommendation rejected"
        recommendation = recommendation.model_copy(
            update={
                "action": "decline",
                "refundAmount": 0,
                "requiresApproval": False,
            }
        )

    stages.append("⏳ Response Writer is drafting the reply")

    details = {
        "intake": model_data(workflow_state["intake"]),
        "policy": model_data(workflow_state["policy"]),
        "order": model_data(workflow_state["order"]),
        "history": model_data(workflow_state["history"]),
        "recommendation": model_data(recommendation),
    }

    try:
        response = await run_response_writer(
            workflow_state["intake"],
            workflow_state["policy"],
            workflow_state["order"],
            recommendation,
            default_client(),
        )

        stages[-1] = "✅ Response Writer completed"

        return (
            "\n\n".join(stages),
            details,
            response,
            {},
            hidden_button("Approve"),
            hidden_button("Reject"),
        )

    except Exception as exc:
        stages[-1] = f"❌ Response Writer failed: {exc}"

        return (
            "\n\n".join(stages),
            details,
            "",
            workflow_state,
            visible_button("Approve", "primary"),
            visible_button("Reject", "stop"),
        )


async def approve_workflow(workflow_state):
    return await complete_approval(workflow_state, True)


async def reject_workflow(workflow_state):
    return await complete_approval(workflow_state, False)


with gr.Blocks(title="Contoso Complaint Resolution") as app:
    gr.Markdown(
        """
        # Contoso Complaint Resolution

        Run the Microsoft Foundry complaint-resolution system and
        monitor each workflow stage.
        """
    )

    workflow_state = gr.State({})

    with gr.Row():
        with gr.Column(scale=2):
            complaint_input = gr.Textbox(
                label="Customer complaint",
                placeholder=(
                    "Example: Order CR-10432 arrived damaged "
                    "and I would like a refund."
                ),
                lines=7,
            )

            iteration_input = gr.Radio(
                choices=[
                    "Iteration 1 — Grounded Advisor",
                    "Iteration 2 — Specialist Workflow",
                    "Iteration 3 — Full Multi-Agent System",
                ],
                value="Iteration 3 — Full Multi-Agent System",
                label="Workflow",
            )

            run_button = gr.Button(
                "Run workflow",
                variant="primary",
            )

        with gr.Column(scale=1):
            progress_output = gr.Markdown(
                "Workflow progress will appear here."
            )

    with gr.Row():
        approve_button = gr.Button(
            "Approve",
            visible=False,
            variant="primary",
        )
        reject_button = gr.Button(
            "Reject",
            visible=False,
            variant="stop",
        )

    structured_output = gr.JSON(
        label="Agent outputs",
    )

    final_output = gr.Textbox(
        label="Final customer response",
        lines=12,
        interactive=False,
    )

    outputs = [
        progress_output,
        structured_output,
        final_output,
        workflow_state,
        approve_button,
        reject_button,
    ]

    run_button.click(
        fn=run_workflow,
        inputs=[
            complaint_input,
            iteration_input,
        ],
        outputs=outputs,
    )

    approve_button.click(
        fn=approve_workflow,
        inputs=[workflow_state],
        outputs=outputs,
    )

    reject_button.click(
        fn=reject_workflow,
        inputs=[workflow_state],
        outputs=outputs,
    )


if __name__ == "__main__":
    app.queue().launch(inbrowser=True)