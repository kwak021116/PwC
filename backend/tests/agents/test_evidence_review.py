from datetime import date

from atech_review.evidence_review import (
    anchor_batch_quotes,
    _cutoff_transfer_source_error,
    enforce_cutoff_evidence_chain,
    normalize_calculation_request,
    normalize_requirements_for_review_type,
    normalize_supported_review_type,
    quote_matches_page,
    review_case_group,
    validate_requirements,
)
from atech_review.evidence_schema import (
    CalculationParameter,
    CalculationRequest,
    DocumentPage,
    DocumentRecord,
    EvidenceBatchDraft,
    EvidenceCaseDraft,
    EvidenceFinding,
    EvidenceRequirement,
)


def test_missing_transfer_condition_cannot_use_shipping_date_as_condition_date():
    """계약상 통제 이전 조건이 없으면 선적일은 조건 충족일 근거가 될 수 없다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X001",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=True, source_fact_names=["invoice_date"]),
            EvidenceRequirement(
                key="transfer_condition",
                satisfied=False,
                missing_item="공급계약서의 인수·검수·통제 이전 조건",
            ),
            EvidenceRequirement(key="condition_satisfied_date", satisfied=True, source_fact_names=["shipping_date"]),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["invoice.pdf", "bill_of_lading.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="invoice_date",
                value="2026-12-30",
                unit="ISO_DATE",
                document_id="invoice.pdf",
                page=1,
                quote="Invoice Date: 2026-12-30",
            ),
            EvidenceFinding(
                fact_name="shipping_date",
                value="2027-01-03",
                unit="ISO_DATE",
                document_id="bill_of_lading.pdf",
                page=1,
                quote="On Board Date: 2027-01-03",
            ),
        ],
        calculation_request=CalculationRequest(
            method="cutoff_exposure",
            parameters=[
                CalculationParameter(
                    name="condition_satisfied_date",
                    value="2027-01-03",
                    source_fact_name="shipping_date",
                )
            ],
        ),
    )

    result = enforce_cutoff_evidence_chain(draft)

    requirements = {item.key: item for item in result.requirements}
    assert requirements["reference_date"].satisfied is True
    assert requirements["transfer_condition"].satisfied is False
    assert requirements["condition_satisfied_date"].satisfied is False
    assert "조건 충족일" in requirements["condition_satisfied_date"].missing_item
    assert result.evidence_status == "Insufficient"
    assert result.workflow_status == "Pending"
    assert result.calculation_request is None


def test_complete_cutoff_evidence_becomes_ready_even_when_condition_date_is_after_closing():
    """증빙 충족 여부와 결산일 비교는 분리해 4단계가 날짜를 계산한다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X005",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=True, source_fact_names=["contract_period"]),
            EvidenceRequirement(
                key="transfer_condition", satisfied=True, source_fact_names=["acceptance_term"]
            ),
            EvidenceRequirement(
                key="condition_satisfied_date", satisfied=True, source_fact_names=["acceptance_date"]
            ),
        ],
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=["contract.pdf", "acceptance.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="contract_period",
                value="2026-01-01 ~ 2026-12-31",
                unit="PERIOD",
                document_id="contract.pdf",
                page=1,
                quote="계약기간은 2026년 1월 1일부터 2026년 12월 31일까지다.",
            ),
            EvidenceFinding(
                fact_name="acceptance_term",
                value="고객 검수 완료 시 통제 이전",
                unit="TEXT",
                document_id="contract.pdf",
                page=1,
                quote="고객 검수가 완료된 때 통제가 이전된다.",
            ),
            EvidenceFinding(
                fact_name="acceptance_date",
                value="2027-01-04",
                unit="ISO_DATE",
                document_id="acceptance.pdf",
                page=1,
                quote="검수 완료일: 2027-01-04",
            ),
        ],
        missing_items=["결산일 이전 최종 검수"],
        request_reason="최종 검수가 결산일 후입니다.",
    )

    result = enforce_cutoff_evidence_chain(draft)

    assert result.evidence_status == "Sufficient"
    assert result.workflow_status == "ReadyForCalculation"
    assert result.risk is None
    assert result.missing_items == []
    assert result.calculation_request is not None
    assert result.calculation_request.parameters[0].value == "2027-01-04"


def test_cutoff_transfer_condition_cannot_be_supported_by_bill_of_lading_date_alone():
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X006",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=True, source_fact_names=["invoice_date"]),
            EvidenceRequirement(key="transfer_condition", satisfied=True, source_fact_names=["transfer"]),
            EvidenceRequirement(
                key="condition_satisfied_date", satisfied=True, source_fact_names=["ship_date"]
            ),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["invoice.pdf", "bill_of_lading.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="transfer",
                value="On Board Date",
                unit="TEXT",
                document_id="bill_of_lading.pdf",
                page=1,
                quote="On Board Date: 2026-12-30",
            ),
        ],
    )
    documents = {
        "bill_of_lading.pdf": DocumentRecord(
            document_id="bill_of_lading.pdf",
            file_name="CGlobal_BillOfLading.pdf",
        )
    }

    error = _cutoff_transfer_source_error(draft, documents)

    assert error is not None
    assert "계약상" in error


def test_transfer_condition_label_cannot_turn_shipping_date_into_contract_evidence():
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X008",
        review_type="cutoff",
        requirements=[EvidenceRequirement(
            key="transfer_condition", satisfied=True, source_fact_names=["transfer"]
        )],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["transport.pdf"],
        findings=[EvidenceFinding(
            fact_name="transfer", value="통제 이전 조건: 선적 시점", unit="TEXT",
            document_id="transport.pdf", page=1, quote="On Board Date: 2026-12-30",
        )],
    )
    documents = {"transport.pdf": DocumentRecord(
        document_id="transport.pdf", file_name="transport.pdf"
    )}
    # An invented field label must not replace the contractual clause in the quote.
    assert _cutoff_transfer_source_error(draft, documents) is not None


def test_cutoff_transfer_condition_accepts_contractual_acceptance_clause():
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X007",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=True, source_fact_names=["invoice_date"]),
            EvidenceRequirement(key="transfer_condition", satisfied=True, source_fact_names=["transfer"]),
            EvidenceRequirement(
                key="condition_satisfied_date", satisfied=True, source_fact_names=["acceptance_date"]
            ),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["contract.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="transfer",
                value="고객 최종 검수 승인 시 납품 완료",
                unit="TEXT",
                document_id="contract.pdf",
                page=1,
                quote="최종 검수 승인 시 납품 완료로 본다.",
            ),
        ],
    )
    documents = {
        "contract.pdf": DocumentRecord(document_id="contract.pdf", file_name="supply_contract.pdf")
    }

    assert _cutoff_transfer_source_error(draft, documents) is None


def test_shipping_documents_cannot_bypass_cutoff_pending_as_evidence_only():
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X002",
        review_type="evidence_only",
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=["CommercialInvoice.pdf", "BillOfLading.pdf"],
        missing_items=["계약서"],
        request_reason="계약서 없음",
    )

    result = normalize_supported_review_type(draft)

    assert result.review_type == "cutoff"
    assert result.workflow_status == "Pending"
    assert {item.key for item in result.requirements} == {
        "reference_date",
        "transfer_condition",
        "condition_satisfied_date",
    }


def test_anchor_replaces_normalized_percentage_summary_with_pdf_quote():
    """0.03으로 구조화된 비율도 PDF의 3% 원문 인용으로 재고정한다."""
    source_quote = "연간 구매금액의 3%를 판매장려금으로 지급한다."
    batch = EvidenceBatchDraft(
        results=[
            EvidenceCaseDraft(
                case_id="SCR-REBATE-X001",
                review_type="evidence_only",
                evidence_status="Insufficient",
                workflow_status="Pending",
                risk="Not Assessed",
                linked_documents=["contract.pdf"],
                findings=[
                    EvidenceFinding(
                        fact_name="rate",
                        value=0.03,
                        unit="RATE",
                        document_id="contract.pdf",
                        page=1,
                        quote="리베이트율 3%",
                    )
                ],
            )
        ]
    )
    documents = [
        DocumentRecord(
            document_id="contract.pdf",
            file_name="contract.pdf",
            pages=[DocumentPage(page=1, text=source_quote)],
        )
    ]

    anchored = anchor_batch_quotes(batch, documents)
    quote = anchored.results[0].findings[0].quote

    assert quote == source_quote
    assert quote_matches_page(quote, source_quote)


def test_pending_requirement_can_cite_existing_document_while_requesting_missing_evidence():
    """없는 계약 조건을 설명하기 위해 선적서류를 인용해도 Pending 초안은 유효하다."""
    requirement = EvidenceRequirement(
        key="transfer_condition",
        satisfied=False,
        source_fact_names=["shipping_date"],
        missing_item="공급계약서의 인수·검수·통제 이전 조건",
    )

    assert requirement.satisfied is False
    assert requirement.source_fact_names == ["shipping_date"]


def test_complete_annual_rebate_evidence_overrides_incorrect_cutoff_label():
    """계약기간·기준금액·비율이 모두 있으면 잘못된 cutoff 라벨을 연간 리베이트로 정규화한다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-REBATE-X002",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=False, missing_item="기준일"),
            EvidenceRequirement(key="transfer_condition", satisfied=False, missing_item="통제 이전 조건"),
            EvidenceRequirement(key="condition_satisfied_date", satisfied=False, missing_item="조건 충족일"),
        ],
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=["contract.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="contract_period",
                value="2026-01-01 ~ 2026-12-31",
                unit="PERIOD",
                document_id="contract.pdf",
                page=1,
                quote="계약기간: 2026-01-01부터 2026-12-31까지",
            ),
            EvidenceFinding(
                fact_name="threshold_krw",
                value=5_000_000_000,
                unit="KRW",
                document_id="contract.pdf",
                page=1,
                quote="연간 구매금액 5,000,000,000원 초과 시",
            ),
            EvidenceFinding(
                fact_name="rate",
                value=0.03,
                unit="RATE",
                document_id="contract.pdf",
                page=1,
                quote="구매금액의 3%를 지급한다",
            ),
        ],
    )

    result = normalize_supported_review_type(draft)

    assert result.review_type == "annual_rebate"
    assert result.workflow_status == "ReadyForCalculation"
    assert [item.key for item in result.requirements] == ["contract_period", "threshold", "rate"]


def test_evidence_only_allows_unclassified_document_fact():
    """검토 조건과 무관한 문서 사실만으로는 evidence_only를 막지 않는다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-OTHER-X001",
        review_type="evidence_only",
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=["contract.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="document_title",
                value="공급계약서",
                unit="TEXT",
                document_id="contract.pdf",
                page=1,
                quote="공급계약서",
            )
        ],
        missing_items=["쟁점 관련 계약 조건"],
        request_reason="검토 조건과 연결되는 사실을 확인하지 못했습니다.",
    )

    assert validate_requirements(draft) == []


def test_complete_annual_facts_override_evidence_only_and_extra_requirements():
    """표준 필드로 기간·기준금액·요율이 있으면 Code가 연간 리베이트 경로로 정한다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-MAJOR_CUST-X001",
        review_type="evidence_only",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=False, missing_item="기준일"),
            EvidenceRequirement(key="transfer_condition", satisfied=False, missing_item="통제 이전 조건"),
            EvidenceRequirement(key="condition_satisfied_date", satisfied=False, missing_item="조건 충족일"),
        ],
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=["annual_contract.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="contract_period",
                value="2026-01-01 to 2026-12-31",
                unit="PERIOD",
                document_id="annual_contract.pdf",
                page=3,
                quote="계약기간은 2026년 1월 1일부터 2026년 12월 31일까지로 한다.",
            ),
            EvidenceFinding(
                fact_name="threshold_krw",
                value=5_000_000_000,
                unit="KRW",
                document_id="annual_contract.pdf",
                page=2,
                quote="연간 누적 구매금액이 5,000,000,000원을 초과하는 경우",
            ),
            EvidenceFinding(
                fact_name="rate",
                value=0.03,
                unit="RATE",
                document_id="annual_contract.pdf",
                page=2,
                quote="해당 연도 전체 구매금액의 3%를 판매장려금으로 지급한다.",
            ),
        ],
        missing_items=["관련 계약·증빙"],
        request_reason="검토 결론에 필요한 근거가 부족합니다.",
    )

    result = normalize_supported_review_type(draft)

    assert result.review_type == "annual_rebate"
    assert result.workflow_status == "ReadyForCalculation"
    assert result.calculation_request is not None


def test_live_b001_threshold_alias_normalizes_stage4_parameters():
    """현재 저장된 B전자 산출물의 threshold 이름과 불필요한 합계값을 Stage 4 계약으로 정규화한다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-MAJOR_CUST-B001",
        review_type="annual_rebate",
        requirements=[
            EvidenceRequirement(key="contract_period", satisfied=True, source_fact_names=["contract_period"]),
            EvidenceRequirement(key="threshold", satisfied=True, source_fact_names=["threshold"]),
            EvidenceRequirement(key="rate", satisfied=True, source_fact_names=["rate"]),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["B전자_2026_연간공급계약서.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="contract_period",
                value="2026-01-01 to 2026-12-31",
                unit="date range",
                document_id="B전자_2026_연간공급계약서.pdf",
                page=3,
                quote="계약기간은 2026년 1월 1일부터 12월 31일까지다.",
            ),
            EvidenceFinding(
                fact_name="threshold",
                value=5_000_000_000,
                unit="KRW",
                document_id="B전자_2026_연간공급계약서.pdf",
                page=2,
                quote="연간 누적 구매금액이 5,000,000,000원을 초과하는 경우",
            ),
            EvidenceFinding(
                fact_name="rate",
                value=0.03,
                unit="ratio",
                document_id="B전자_2026_연간공급계약서.pdf",
                page=2,
                quote="해당 연도 전체 구매금액의 3%를 판매장려금으로 지급한다.",
            ),
        ],
        calculation_request=CalculationRequest(
            method="calculate_annual_rebate",
            parameters=[
                CalculationParameter(
                    name="contract_period",
                    value="2026-01-01 to 2026-12-31",
                    source_fact_name="contract_period",
                ),
                CalculationParameter(name="threshold", value=5_000_000_000, source_fact_name="threshold"),
                CalculationParameter(name="rate", value=0.03, source_fact_name="rate"),
                CalculationParameter(
                    name="total_purchase_amount", value=5_800_000_000, source_fact_name="total_amount"
                ),
            ],
        ),
    )

    result = normalize_supported_review_type(draft)

    assert result.workflow_status == "ReadyForCalculation"
    assert [item.fact_name for item in result.findings] == [
        "contract_start_date",
        "contract_end_date",
        "threshold_krw",
        "rate",
    ]
    assert [item.name for item in result.calculation_request.parameters] == [
        "contract_start_date",
        "contract_end_date",
        "threshold_krw",
        "rate",
    ]
    assert result.calculation_request.parameters[-1].value == 0.03


def test_annual_contract_cue_is_passed_without_retrying_pending_result(raw_dir):
    """판매장려금 단서는 Agent 입력에만 전달하고 Pending을 강제로 재시도하지 않는다."""
    import pytest

    from atech_review.handoff import load_stage12, snapshots

    if len(snapshots(raw_dir)) < 2:
        pytest.skip("This replay check requires at least two local Stage 1/2 snapshots.")
    stage12 = load_stage12(pick=2)
    case = next(item for item in stage12.result.cases if item.counterparty_code == "B001")
    document_id = "B전자_2026_연간공급계약서.pdf"
    documents = [
        DocumentRecord(
            document_id=document_id,
            file_name=document_id,
            pages=[
                DocumentPage(
                    page=1,
                    text="제6조 연간 판매장려금\n연간 누적 구매금액이 5,000,000,000원을 초과하는 경우 전체 구매금액의 3%를 지급한다.",
                ),
                DocumentPage(page=2, text="제8조 계약기간은 2026년 1월 1일부터 2026년 12월 31일까지다."),
            ],
        )
    ]
    calls: list[dict] = []

    def runner(inputs):
        calls.append(inputs)
        return (
            EvidenceBatchDraft(
                results=[
                    EvidenceCaseDraft(
                        case_id=case.case_id,
                        review_type="evidence_only",
                        evidence_status="Insufficient",
                        workflow_status="Pending",
                        risk="Not Assessed",
                        linked_documents=[document_id],
                        findings=[
                            EvidenceFinding(
                                fact_name="contract_period",
                                value="2026-01-01 to 2026-12-31",
                                unit="PERIOD",
                                document_id=document_id,
                                page=2,
                                quote="제8조 계약기간은 2026년 1월 1일부터 2026년 12월 31일까지다.",
                            )
                        ],
                        missing_items=["관련 계약·증빙"],
                        request_reason="검토 결론에 필요한 근거가 부족합니다.",
                    )
                ]
            ),
            {"successful_requests": 1},
        )

    results, _ = review_case_group(
        [case], documents, date(2026, 12, 31), {}, runner=runner
    )

    assert len(calls) == 1
    assert "판매장려금" in calls[0]["document_review_cues_json"]
    assert results[0].processing_status == "Completed"
    assert results[0].workflow_status == "Pending"


def test_extra_requirement_is_removed_when_all_requirements_for_review_type_exist():
    """한 검토 유형의 필수 requirement가 모두 있으면 다른 유형의 추가 requirement는 계산에 쓰지 않는다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-CUTOFF-X003",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=True, source_fact_names=["invoice_date"]),
            EvidenceRequirement(key="transfer_condition", satisfied=True, source_fact_names=["acceptance_term"]),
            EvidenceRequirement(
                key="condition_satisfied_date", satisfied=True, source_fact_names=["acceptance_date"]
            ),
            EvidenceRequirement(key="contract_period", satisfied=False, missing_item="계약기간"),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["contract.pdf"],
    )

    result = normalize_requirements_for_review_type(draft)

    assert [item.key for item in result.requirements] == [
        "reference_date",
        "transfer_condition",
        "condition_satisfied_date",
    ]
    assert "제거" in result.warnings[-1]


def test_anchor_accepts_equivalent_date_format_from_pdf():
    """구조화된 ISO 날짜는 PDF의 0 생략 날짜 표기에도 원문 인용을 찾는다."""
    source_quote = "Acceptance Date: 2027/1/4"
    batch = EvidenceBatchDraft(
        results=[
            EvidenceCaseDraft(
                case_id="SCR-CUTOFF-X004",
                review_type="evidence_only",
                evidence_status="Insufficient",
                workflow_status="Pending",
                risk="Not Assessed",
                linked_documents=["acceptance.pdf"],
                findings=[
                    EvidenceFinding(
                        fact_name="condition_satisfied_date",
                        value="2027-01-04",
                        unit="ISO_DATE",
                        document_id="acceptance.pdf",
                        page=1,
                        quote="고객 인수일은 2027년 1월 4일",
                    )
                ],
            )
        ]
    )
    documents = [
        DocumentRecord(
            document_id="acceptance.pdf",
            file_name="acceptance.pdf",
            pages=[DocumentPage(page=1, text=source_quote)],
        )
    ]

    anchored = anchor_batch_quotes(batch, documents)

    assert anchored.results[0].findings[0].quote == source_quote


def test_maintenance_request_uses_contract_limit_as_stage4_limit_parameter():
    """4단계는 원장을 집계하므로 유지보수 계약 한도만 limit_krw로 넘긴다."""
    draft = EvidenceCaseDraft(
        case_id="SCR-MAINT-X001",
        review_type="maintenance_limit",
        requirements=[
            EvidenceRequirement(key="contract_limit", satisfied=True, source_fact_names=["contract_limit"]),
            EvidenceRequirement(key="work_nature", satisfied=True, source_fact_names=["work_nature"]),
            EvidenceRequirement(
                key="completed_work_amounts", satisfied=True, source_fact_names=["completed_work_amounts"]
            ),
            EvidenceRequirement(
                key="completion_evidence", satisfied=True, source_fact_names=["completion_evidence"]
            ),
        ],
        evidence_status="Sufficient",
        workflow_status="ReadyForCalculation",
        linked_documents=["maintenance_contract.pdf"],
        findings=[
            EvidenceFinding(
                fact_name="contract_limit",
                value=150_000_000,
                unit="KRW",
                document_id="maintenance_contract.pdf",
                page=1,
                quote="계약 한도금액은 150,000,000원이다.",
            ),
            EvidenceFinding(
                fact_name="work_nature",
                value="유지보수",
                unit="TEXT",
                document_id="maintenance_contract.pdf",
                page=1,
                quote="유지보수 업무를 수행한다.",
            ),
            EvidenceFinding(
                fact_name="completed_work_amounts",
                value=147_500_000,
                unit="KRW",
                document_id="maintenance_contract.pdf",
                page=1,
                quote="완료 작업금액은 147,500,000원이다.",
            ),
            EvidenceFinding(
                fact_name="completion_evidence",
                value="completed",
                unit="TEXT",
                document_id="maintenance_contract.pdf",
                page=1,
                quote="작업 완료를 확인한다.",
            ),
        ],
        calculation_request=CalculationRequest(
            method="maintenance_limit",
            parameters=[
                CalculationParameter(
                    name="contract_limit", value=150_000_000, source_fact_name="contract_limit"
                )
            ],
        ),
    )

    result = normalize_calculation_request(draft)

    assert result.calculation_request is not None
    assert result.calculation_request.parameters[0].name == "limit_krw"
    assert result.calculation_request.parameters[0].value == 150_000_000
