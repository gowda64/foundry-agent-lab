# Pro-code Contoso Agent Lab

This folder contains the code-first version of the Contoso complaint-resolution lab.

Use [`START-HERE.md`](./START-HERE.md) as the implementation guide.

## Quick links

- [Start the pro-code guide](./START-HERE.md)
- [If you get stuck](./START-HERE.md#if-you-get-stuck)
- [Foundry-first data model](./START-HERE.md#foundry-first-data-model)
- [Upload the seed data](./START-HERE.md#upload-the-seed-data)
- [Iteration 1 — Grounded Advisor in code](./START-HERE.md#iteration-1--grounded-advisor-in-code)
- [Iteration 2 — First Workflow in code](./START-HERE.md#iteration-2--first-workflow-in-code)
- [Iteration 3 — Full System in code](./START-HERE.md#iteration-3--full-system-in-code)
- [Iteration 3 terminal commands](./START-HERE.md#iteration-3-terminal-commands)
- [Testing contracts](./START-HERE.md#testing-contracts)
- [Run Iteration 3 in DevUI](./START-HERE.md#agent-framework-devui)
- [DevUI test complaints](./START-HERE.md#devui-test-complaints)

## Implementation strategy

- Keep the same iterations as the [portal lab](../LAB-contoso-agent-workflow_Version3.md): [Iteration 1](../LAB-contoso-agent-workflow_Version3.md#iteration-1--the-grounded-advisor), [Iteration 2](../LAB-contoso-agent-workflow_Version3.md#iteration-2--the-first-workflow), and [Iteration 3](../LAB-contoso-agent-workflow_Version3.md#iteration-3--the-full-system).
- Keep Iteration 1 as one `Complaint Advisor` agent. Do not decompose it until Iteration 2.
- Keep each agent prompt in [`prompts/`](./prompts/).
- Keep typed JSON contracts in [`src/contoso_lab/models.py`](./src/contoso_lab/models.py).
- Put all Microsoft Agent Framework / Foundry SDK integration in [`src/contoso_lab/foundry_client.py`](./src/contoso_lab/foundry_client.py).
- Keep orchestration code separated by iteration:
  - [`iteration1_grounded_advisor.py`](./src/contoso_lab/iteration1_grounded_advisor.py)
  - [`iteration2_first_workflow.py`](./src/contoso_lab/iteration2_first_workflow.py)
  - [`iteration3_full_system.py`](./src/contoso_lab/iteration3_full_system.py)
- Treat [`../data/`](../data/) as seed assets for Foundry IQ / tools. Do not build runtime business logic that reads those CSV/Markdown files directly, except parsing `sample-complaints.md` as local test input.

## Status

This is a Foundry-first skeleton. The TODO comments in [`foundry_client.py`](./src/contoso_lab/foundry_client.py) tell you exactly where to add Agent Framework code, how to build agents with `FoundryChatClient`, where to attach tools, and how to validate outputs with the Pydantic models.
