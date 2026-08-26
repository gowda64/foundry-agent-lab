import asyncio

from contoso_lab.config import Settings, get_settings
from contoso_lab.data_sources import load_sample_complaints, validate_seed_data_files
from contoso_lab.devui_workflow import build_iteration3_workflow
from contoso_lab.foundry_client import FoundryAgentClient
from contoso_lab.iteration1_grounded_advisor import extract_customer_id, extract_order_id
from contoso_lab.iteration2_first_workflow import run_iteration2_details
from contoso_lab.iteration3_full_system import approval_required, run_iteration3_details
from contoso_lab.models import HistoryFinding, IntakeResult, OrderDetails, PolicyFinding, Recommendation


def test_data_dir_resolves_to_preloaded_seed_data() -> None:
    settings = get_settings()
    assert (settings.data_dir / "orders.csv").exists()
    assert (settings.data_dir / "sample-complaints.md").exists()


def test_seed_data_files_are_present_for_foundry_upload() -> None:
    files = validate_seed_data_files(get_settings().data_dir)
    assert len(files) == 5
    assert any(path.name == "orders.csv" for path in files)
    assert any(path.name == "past-tickets.csv" for path in files)


def test_sample_complaints_parser_loads_cases() -> None:
    cases = load_sample_complaints(get_settings().data_dir)
    assert "1" in cases
    assert "CR-10432" in cases["1"]
    assert "customerId: CUST-8801" in cases["1"]
    assert "45 days ago" in cases["3"]


def test_iteration2_passes_typed_results_sequentially() -> None:
    calls: list[str] = []
    intake = IntakeResult(
        category="damaged_item",
        sentiment="frustrated",
        urgency=3,
        orderId="CR-10432",
        productMentioned="BrewMaster",
        summary="BrewMaster arrived damaged and the customer requests a refund.",
        language="en",
        needsClarification=False,
        clarifyingQuestion=None,
    )
    policy = PolicyFinding(
        eligible=True,
        remedy="refund",
        maxAmount=0,
        clause="3.1 Items reported damaged within 14 days are eligible for a full refund.",
        requiresManagerApproval=False,
        reasoning="Damaged item is eligible for a refund.",
    )

    class FakeClient:
        async def run_intake(self, complaint_text: str) -> IntakeResult:
            calls.append("intake")
            assert complaint_text == "damaged complaint"
            return intake

        async def run_policy(self, received_intake: IntakeResult) -> PolicyFinding:
            calls.append("policy")
            assert received_intake is intake
            return policy

        async def write_response(
            self,
            received_intake: IntakeResult,
            policy_finding: PolicyFinding,
            order_details: OrderDetails | None = None,
            recommendation: Recommendation | None = None,
        ) -> str:
            calls.append("writer")
            assert received_intake is intake
            assert policy_finding is policy
            assert order_details is None
            assert recommendation is None
            return "Customer reply"

    result = asyncio.run(run_iteration2_details("damaged complaint", FakeClient()))  # type: ignore[arg-type]

    assert calls == ["intake", "policy", "writer"]
    assert result.intake is intake
    assert result.policyFinding is policy
    assert result.finalReply == "Customer reply"


def test_response_writer_handoff_excludes_internal_policy_fields() -> None:
    captured_payload: dict[str, object] = {}
    intake = IntakeResult(
        category="wrong_item",
        sentiment="frustrated",
        urgency=3,
        orderId="CR-10444",
        productMentioned="StandMixer 5L",
        summary="Customer received the wrong item.",
        language="en",
        needsClarification=False,
        clarifyingQuestion=None,
    )
    policy = PolicyFinding(
        eligible=True,
        remedy="replacement",
        maxAmount=0,
        clause="6.1 Internal exact clause text.",
        requiresManagerApproval=True,
        reasoning="A replacement is permitted.",
    )

    class CapturingClient(FoundryAgentClient):
        async def _run_agent(self, **kwargs: object) -> str:  # type: ignore[override]
            captured_payload.update(kwargs["payload"])  # type: ignore[arg-type]
            return "Customer-safe reply"

    client = CapturingClient(Settings(foundry_project_endpoint="https://example.invalid"))
    reply = asyncio.run(client.write_response(intake, policy))

    writer_policy = captured_payload["policyFinding"]
    assert isinstance(writer_policy, dict)
    assert "clause" not in writer_policy
    assert "requiresManagerApproval" not in writer_policy
    assert reply == "Customer-safe reply"


def test_iteration3_runs_lookup_branches_concurrently() -> None:
    active_branches = 0
    max_active_branches = 0
    intake = IntakeResult(
        category="damaged_item", sentiment="frustrated", urgency=3, orderId="CR-10432",
        productMentioned="BrewMaster", summary="Damaged BrewMaster.", language="en",
        needsClarification=False, clarifyingQuestion=None,
    )
    order = OrderDetails(
        orderId="CR-10432", customerId="CUST-8801", customer="Rita", item="BrewMaster",
        amount=189, orderDate="2026-07-28", deliveryDate="2026-08-02", status="delivered",
        paymentMethod="visa_ending_4412", daysSinceDelivery=24, found=True,
    )
    policy = PolicyFinding(
        eligible=True, remedy="refund", maxAmount=189, clause="4.2 Refund permitted.",
        requiresManagerApproval=False, reasoning="Refund permitted.",
    )
    history = HistoryFinding(
        similarCases=[], commonResolution="none found", averageRefund=0,
        repeatCustomer=False, confidence="low",
    )
    recommendation = Recommendation(
        action="refund", refundAmount=189, rationale="Eligible refund.",
        requiresApproval=False, confidence="high", customerContextNote=None,
    )

    async def overlap(result: object) -> object:
        nonlocal active_branches, max_active_branches
        active_branches += 1
        max_active_branches = max(max_active_branches, active_branches)
        await asyncio.sleep(0)
        active_branches -= 1
        return result

    class ParallelClient:
        async def run_intake(self, complaint_text: str) -> IntakeResult:
            return intake

        async def lookup_order(self, order_id: str | None) -> OrderDetails:
            return await overlap(order)  # type: ignore[return-value]

        async def run_policy(self, received_intake: IntakeResult) -> PolicyFinding:
            return await overlap(policy)  # type: ignore[return-value]

        async def search_history(self, received_intake: IntakeResult, customer_id: str | None) -> HistoryFinding:
            return await overlap(history)  # type: ignore[return-value]

        async def resolve(self, *args: object) -> Recommendation:
            return recommendation

        async def write_response(self, *args: object) -> str:
            return "Final reply"

    result = asyncio.run(run_iteration3_details("complaint", client=ParallelClient()))  # type: ignore[arg-type]

    assert max_active_branches == 3
    assert result.finalReply == "Final reply"


def test_iteration3_halts_before_writer_when_approval_required() -> None:
    writer_called = False
    intake = IntakeResult(
        category="damaged_item", sentiment="frustrated", urgency=3, orderId="CR-10455",
        productMentioned="Espresso Machine", summary="Damaged $450 machine.", language="en",
        needsClarification=False, clarifyingQuestion=None,
    )
    order = OrderDetails(
        orderId="CR-10455", customerId="CUST-8824", customer="Aisha", item="Espresso Machine",
        amount=450, orderDate="2026-08-08", deliveryDate="2026-08-13", status="delivered",
        paymentMethod="visa_ending_8823", daysSinceDelivery=13, found=True,
    )
    policy = PolicyFinding(
        eligible=True, remedy="refund", maxAmount=450, clause="3.1 Refund permitted.",
        requiresManagerApproval=True, reasoning="High-value refund.",
    )
    history = HistoryFinding(
        similarCases=[], commonResolution="none found", averageRefund=0,
        repeatCustomer=False, confidence="low",
    )
    recommendation = Recommendation(
        action="refund", refundAmount=450, rationale="Eligible high-value refund.",
        requiresApproval=True, confidence="high", customerContextNote=None,
    )

    class ApprovalClient:
        async def run_intake(self, complaint_text: str) -> IntakeResult: return intake
        async def lookup_order(self, order_id: str | None) -> OrderDetails: return order
        async def run_policy(self, received_intake: IntakeResult) -> PolicyFinding: return policy
        async def search_history(self, received_intake: IntakeResult, customer_id: str | None) -> HistoryFinding: return history
        async def resolve(self, *args: object) -> Recommendation: return recommendation
        async def write_response(self, *args: object) -> str:
            nonlocal writer_called
            writer_called = True
            return "Must not be written"

    result = asyncio.run(run_iteration3_details("complaint", client=ApprovalClient()))  # type: ignore[arg-type]

    assert result.approvalRequired is True
    assert result.finalReply is None
    assert writer_called is False


def test_iteration3_devui_workflow_runs_all_visible_stages() -> None:
    intake = IntakeResult(
        category="damaged_item", sentiment="frustrated", urgency=3, orderId="CR-10432",
        productMentioned="BrewMaster", summary="Damaged BrewMaster.", language="en",
        needsClarification=False, clarifyingQuestion=None,
    )
    order = OrderDetails(
        orderId="CR-10432", customerId="CUST-8801", customer="Rita", item="BrewMaster",
        amount=189, orderDate="2026-07-28", deliveryDate="2026-08-02", status="delivered",
        paymentMethod="visa_ending_4412", daysSinceDelivery=24, found=True,
    )
    policy = PolicyFinding(
        eligible=True, remedy="refund", maxAmount=189, clause="4.2 Refund permitted.",
        requiresManagerApproval=False, reasoning="Refund permitted.",
    )
    history = HistoryFinding(
        similarCases=[], commonResolution="none found", averageRefund=0,
        repeatCustomer=False, confidence="low",
    )
    recommendation = Recommendation(
        action="refund", refundAmount=189, rationale="Eligible refund.",
        requiresApproval=False, confidence="high", customerContextNote=None,
    )

    class WorkflowClient:
        async def run_intake(self, complaint_text: str) -> IntakeResult: return intake
        async def lookup_order(self, order_id: str | None) -> OrderDetails: return order
        async def run_policy(self, received_intake: IntakeResult) -> PolicyFinding: return policy
        async def search_history(self, received_intake: IntakeResult, customer_id: str | None) -> HistoryFinding: return history
        async def resolve(self, *args: object) -> Recommendation: return recommendation
        async def write_response(self, *args: object) -> str: return "Final DevUI reply"

    workflow = build_iteration3_workflow(WorkflowClient())  # type: ignore[arg-type]
    executor_ids = [executor.id for executor in workflow.get_executors_list()]
    first_result = asyncio.run(workflow.run("first complaint"))
    second_result = asyncio.run(workflow.run("second complaint"))

    assert executor_ids == [
        "intake", "order-lookup", "policy", "history", "resolution", "approval-gate", "response-writer",
    ]
    assert first_result.get_outputs() == ["Final DevUI reply"]
    assert second_result.get_outputs() == ["Final DevUI reply"]


def test_iteration3_devui_workflow_stops_at_approval_gate() -> None:
    writer_called = False
    intake = IntakeResult(
        category="damaged_item", sentiment="frustrated", urgency=4, orderId="CR-10455",
        productMentioned="Espresso Machine Deluxe", summary="Damaged espresso machine.", language="en",
        needsClarification=False, clarifyingQuestion=None,
    )
    order = OrderDetails(
        orderId="CR-10455", customerId="CUST-8824", customer="Aisha", item="Espresso Machine Deluxe",
        amount=450, orderDate="2026-08-08", deliveryDate="2026-08-13", status="delivered",
        paymentMethod="visa_ending_8823", daysSinceDelivery=13, found=True,
    )
    policy = PolicyFinding(
        eligible=True, remedy="refund", maxAmount=450, clause="3.1 Refund permitted.",
        requiresManagerApproval=True, reasoning="High-value refund.",
    )
    history = HistoryFinding(
        similarCases=[], commonResolution="none found", averageRefund=0,
        repeatCustomer=False, confidence="low",
    )
    recommendation = Recommendation(
        action="refund", refundAmount=450, rationale="Eligible high-value refund.",
        requiresApproval=True, confidence="high", customerContextNote=None,
    )

    class ApprovalWorkflowClient:
        async def run_intake(self, complaint_text: str) -> IntakeResult: return intake
        async def lookup_order(self, order_id: str | None) -> OrderDetails: return order
        async def run_policy(self, received_intake: IntakeResult) -> PolicyFinding: return policy
        async def search_history(self, received_intake: IntakeResult, customer_id: str | None) -> HistoryFinding: return history
        async def resolve(self, *args: object) -> Recommendation: return recommendation
        async def write_response(self, *args: object) -> str:
            nonlocal writer_called
            writer_called = True
            return "Must not be written"

    workflow = build_iteration3_workflow(ApprovalWorkflowClient())  # type: ignore[arg-type]
    result = asyncio.run(workflow.run("high-value complaint"))

    assert len(result.get_outputs()) == 1
    assert result.get_outputs()[0].startswith("HUMAN_APPROVAL_REQUIRED")
    assert '"refundAmount": 450.0' in result.get_outputs()[0]
    assert writer_called is False


def test_order_and_customer_extraction_from_complaint() -> None:
    cases = load_sample_complaints(get_settings().data_dir)
    assert extract_order_id(cases["1"]) == "CR-10432"
    assert extract_customer_id(cases["1"]) == "CUST-8801"


def test_unknown_order_contract_prevents_fabrication() -> None:
    result = OrderDetails(
        orderId="CR-99999",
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
    assert result.found is False
    assert result.customer is None
    assert result.amount is None


def test_high_value_refund_requires_approval() -> None:
    intake = IntakeResult(
        category="damaged_item",
        sentiment="frustrated",
        urgency=3,
        orderId="CR-10455",
        productMentioned="Espresso Machine Deluxe",
        summary="High-value espresso machine arrived damaged.",
        language="en",
        needsClarification=False,
        clarifyingQuestion=None,
    )
    policy = PolicyFinding(
        eligible=True,
        remedy="refund",
        maxAmount=450,
        clause="3.1 Items reported damaged within 14 days...",
        requiresManagerApproval=True,
        reasoning="Damaged on arrival and refund exceeds threshold.",
    )
    recommendation = Recommendation(
        action="refund",
        refundAmount=450,
        rationale="Eligible under policy but exceeds approval threshold.",
        requiresApproval=True,
        confidence="high",
        customerContextNote=None,
    )
    assert approval_required(intake, policy, recommendation) is True


def test_fraud_requires_approval_even_under_threshold() -> None:
    intake = IntakeResult(
        category="fraud",
        sentiment="angry",
        urgency=5,
        orderId="CR-10450",
        productMentioned="Milk Frother",
        summary="Customer reports suspected fraud and non-delivery.",
        language="en",
        needsClarification=False,
        clarifyingQuestion=None,
    )
    policy = PolicyFinding(
        eligible=True,
        remedy="refund",
        maxAmount=26,
        clause="5.2 Any case categorised as fraud or suspected fraud requires manager approval regardless of value.",
        requiresManagerApproval=True,
        reasoning="Fraud category requires approval.",
    )
    recommendation = Recommendation(
        action="refund",
        refundAmount=26,
        rationale="Low value but suspected fraud.",
        requiresApproval=True,
        confidence="medium",
        customerContextNote=None,
    )
    assert approval_required(intake, policy, recommendation) is True


def test_no_order_complaint_contract() -> None:
    intake = IntakeResult(
        category="late_delivery",
        sentiment="angry",
        urgency=3,
        orderId=None,
        productMentioned=None,
        summary="Customer says a recent delivery has not arrived properly.",
        language="en",
        needsClarification=True,
        clarifyingQuestion="What is your order ID?",
    )
    assert intake.needsClarification is True
    assert intake.orderId is None
    assert intake.clarifyingQuestion
