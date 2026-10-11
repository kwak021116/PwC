"""Build validated Agent03/04 handoffs from Stage 2, 3 and 4 artifacts."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from pydantic import TypeAdapter

from changhoon_review.models import (
    CalculationBundle,
    CalculationResultInput,
    CaseInput,
    EvidenceReference,
    EvidenceRequirementInput,
    EvidenceReviewInput,
    ExtractedCondition,
    ReviewPackage,
    stage2_finding_id,
)

from .calculation_schema import CalculationResult
from .evidence_schema import EvidenceReviewResult
from .schema import Case, ScreeningResult

# Stage 3 has emitted both the older ``threshold`` name and the canonical
# ``threshold_krw`` name. Resolve known aliases at this boundary so downstream
# Agent 03/04 inputs do not depend on the producer's field spelling.
_FACT_ALIASES: dict[str, tuple[str, ...]] = {
    "rate": ("rate", "annual_rebate_rate"),
    "threshold": ("threshold", "threshold_krw", "annual_rebate_threshold"),
    "condition_satisfied_date": ("condition_satisfied_date",),
    "contract_limit": ("contract_limit", "limit_krw"),
}


def _find_fact(evidence: EvidenceReviewResult, canonical_name: str):
    aliases = _FACT_ALIASES.get(canonical_name, (canonical_name,))
    by_name = {finding.fact_name: finding for finding in evidence.findings}
    return next((by_name[name] for name in aliases if name in by_name), None)


def _fact_reference(ref_by_fact: dict[str, list[str]], canonical_name: str) -> str | None:
    aliases = _FACT_ALIASES.get(canonical_name, (canonical_name,))
    return next((ref_by_fact[name][0] for name in aliases if ref_by_fact.get(name)), None)


def _ref_id(case_id: str, index: int) -> str:
    return f"{case_id}:E{index + 1}"


def _evidence_input(case: Case, result: EvidenceReviewResult) -> tuple[EvidenceReviewInput, dict[str, list[str]]]:
    findings = list(result.findings)
    ref_by_fact: dict[str, list[str]] = {}
    references: list[EvidenceReference] = []
    for index, finding in enumerate(findings):
        reference_id = _ref_id(case.case_id, index)
        ref_by_fact.setdefault(finding.fact_name, []).append(reference_id)
        references.append(
            EvidenceReference(
                reference_id=reference_id,
                file_id=finding.document_id,
                filename=Path(finding.document_id).name,
                kind="PDF",
                page_number=finding.page,
                section=finding.fact_name,
                quote=finding.quote,
                summary=f"{finding.fact_name}: {finding.value} {finding.unit}",
                source_text=None,
            )
        )

    conditions = [
        ExtractedCondition(
            condition_id=f"{case.case_id}:C{index + 1}",
            name=finding.fact_name,
            value=str(finding.value),
            interpretation=f"Stage 3 추출값 (unit={finding.unit})",
            evidence_reference_ids=[_ref_id(case.case_id, index)],
        )
        for index, finding in enumerate(findings)
    ]

    if result.processing_status == "Failed":
        status = "Not Assessed"
    else:
        status = result.evidence_status or "Not Assessed"

    notes = list(result.warnings)
    for note in (result.request_reason, result.failure_reason):
        if note and note not in notes:
            notes.append(note)
    missing = list(result.missing_items)
    if status != "Sufficient" and not missing and not notes:
        missing = ["3단계 증빙 결과에서 판단 사유를 받지 못했습니다."]

    requirements = [
        EvidenceRequirementInput(
            key=requirement.key,
            satisfied=requirement.satisfied,
            evidence_reference_ids=[
                reference_id for name in requirement.source_fact_names for reference_id in ref_by_fact.get(name, [])
            ],
            missing_item=requirement.missing_item,
        )
        for requirement in result.requirements
    ]

    return (
        EvidenceReviewInput(
            status=status,
            review_type=result.review_type,
            requirements=requirements,
            references=references,
            conditions=conditions,
            missing_items=missing,
            notes=notes,
        ),
        ref_by_fact,
    )


def _calculation_input(
    case: Case,
    evidence: EvidenceReviewResult,
    result: CalculationResult,
    ref_by_fact: dict[str, list[str]],
) -> CalculationBundle:
    required = (
        evidence.processing_status == "Completed"
        and evidence.evidence_status == "Sufficient"
        and evidence.review_type in {"annual_rebate", "cutoff", "maintenance_limit"}
    )
    calc_id = f"{case.case_id}:CALC"
    name = result.result_label or result.review_type or "Code 계산"

    if result.processing_status != "Completed":
        item = CalculationResultInput(
            calculation_id=calc_id,
            name=name,
            status=result.processing_status,
            explanation=result.failure_reason or result.skip_reason,
            source_file_ids=result.source_document_ids,
        )
        return CalculationBundle(status=result.processing_status, required=required, results=[item])

    transaction_amounts = {item.txn_id: item.amount for item in case.transactions}
    unknown_transactions = sorted(set(result.source_transaction_ids) - set(transaction_amounts))
    if unknown_transactions:
        raise ValueError(f"{case.case_id}: Stage 4 계산이 Case 밖 전표를 참조합니다: {', '.join(unknown_transactions)}")
    base_amount = sum(transaction_amounts[txn_id] for txn_id in result.source_transaction_ids)

    input_values = {item.name: item.value for item in result.inputs}
    if result.review_type == "annual_rebate":
        rate_finding = _find_fact(evidence, "rate")
        threshold_finding = _find_fact(evidence, "threshold")
        if rate_finding is None or threshold_finding is None:
            raise ValueError(f"{case.case_id}: annual_rebate 계산에 필요한 rate/threshold Evidence가 없습니다.")
        # Stage 3 may express 3% as value=3/unit=percent; Stage 4 already
        # normalized this to a decimal ratio for the actual calculation.
        from .stage4 import _rate

        rate_input = next((item for item in result.inputs if item.name == "rate"), None)
        if rate_input is None:
            raise ValueError(f"{case.case_id}: Stage 4의 정규화된 비율 입력이 없습니다.")
        normalized_rate = float(_rate(rate_input.value, rate_input.unit))
        if normalized_rate != float(_rate(rate_finding.value, rate_finding.unit)):
            raise ValueError(f"{case.case_id}: Stage 3과 Stage 4의 적용 비율이 다릅니다.")
        rate_refs = [
            reference_id
            for reference_id in (
                _fact_reference(ref_by_fact, "rate"),
                _fact_reference(ref_by_fact, "threshold"),
            )
            if reference_id is not None
        ]
        item = CalculationResultInput(
            calculation_id=calc_id,
            name=name,
            status="Completed",
            operation="threshold_percentage",
            inputs={
                "base_amount": base_amount,
                "threshold_amount": threshold_finding.value,
                "threshold_inclusive": False,
                "rate": normalized_rate,
            },
            formula=result.formula,
            result=result.calculated_amount_krw,
            result_unit="KRW",
            source_transaction_ids=result.source_transaction_ids,
            source_file_ids=result.source_document_ids,
            evidence_reference_ids=rate_refs,
            explanation=(
                f"조건 충족={result.condition_met}; Stage 4 method={result.method}; "
                f"계산 입력={json.dumps(input_values, ensure_ascii=False)}"
            ),
        )
    elif result.review_type in {"cutoff", "maintenance_limit"}:
        source_fact = "condition_satisfied_date" if result.review_type == "cutoff" else "contract_limit"
        source_reference = _fact_reference(ref_by_fact, source_fact)
        refs = [source_reference] if source_reference is not None else []
        item = CalculationResultInput(
            calculation_id=calc_id,
            name=name,
            status="Completed",
            operation="sum_transactions",
            inputs={"condition_met": result.condition_met, **input_values},
            formula=result.formula,
            result=result.calculated_amount_krw,
            result_unit="KRW",
            source_transaction_ids=result.source_transaction_ids,
            source_file_ids=result.source_document_ids,
            evidence_reference_ids=refs,
            explanation=f"Stage 4 method={result.method}; 결과={result.result_label}",
        )
    else:
        raise ValueError(f"{case.case_id}: 지원하지 않는 Stage 4 계산 유형: {result.review_type}")

    return CalculationBundle(status="Completed", required=required, results=[item])


def build_review_packages(
    screening: ScreeningResult,
    evidence_results: list[EvidenceReviewResult],
    calculation_results: list[CalculationResult],
    run_id: str,
) -> list[ReviewPackage]:
    cases = {case.case_id: case for case in screening.cases}
    evidence_by_id = {item.case_id: item for item in evidence_results}
    calculation_by_id = {item.case_id: item for item in calculation_results}
    expected = set(cases)
    if set(evidence_by_id) != expected:
        raise ValueError("Stage 2 Case ID와 Stage 3 Evidence 결과 ID가 일치하지 않습니다.")
    if set(calculation_by_id) != expected:
        raise ValueError("Stage 2 Case ID와 Stage 4 계산 결과 ID가 일치하지 않습니다.")

    packages: list[ReviewPackage] = []
    for case in screening.cases:
        evidence = evidence_by_id[case.case_id]
        calculation = calculation_by_id[case.case_id]
        if evidence.counterparty_code != case.counterparty_code:
            raise ValueError(f"{case.case_id}: Case와 Stage 3 거래처 코드가 다릅니다.")
        if calculation.counterparty_code != case.counterparty_code:
            raise ValueError(f"{case.case_id}: Case와 Stage 4 거래처 코드가 다릅니다.")
        if calculation.counterparty_name != case.counterparty_name:
            raise ValueError(f"{case.case_id}: Case와 Stage 4 거래처명이 다릅니다.")
        if evidence.processing_status == "Failed" and calculation.processing_status == "Completed":
            raise ValueError(f"{case.case_id}: Stage 3 Failed 결과 뒤에 Stage 4 Completed가 연결됐습니다.")
        evidence_input, ref_by_fact = _evidence_input(case, evidence)
        calculation_input = _calculation_input(case, evidence, calculation, ref_by_fact)
        case_payload = case.model_dump(mode="json")
        for index, finding in enumerate(case_payload.get("findings", []), start=1):
            finding["finding_id"] = stage2_finding_id(case.case_id, index)
        package = ReviewPackage(
            run_id=run_id,
            closing_date=screening.closing_date,
            case=CaseInput.model_validate(case_payload),
            evidence_review=evidence_input,
            calculation=calculation_input,
        )
        packages.append(package)
    return packages


def write_handoffs(packages: list[ReviewPackage], output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=False)
    paths: list[Path] = []
    for package in packages:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", package.case.case_id)
        path = output_dir / f"{safe_id}.json"
        path.write_text(
            json.dumps(package.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        paths.append(path)
    manifest = {
        "handoff_version": "agent34.v2",
        "run_id": packages[0].run_id if packages else None,
        "count": len(paths),
        "files": [path.name for path in paths],
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return paths


def prepare_from_run(run_dir: Path, output_dir: Path | None = None) -> list[Path]:
    if not run_dir.is_dir():
        raise FileNotFoundError(f"실행 폴더를 찾을 수 없습니다: {run_dir}")
    normalized_path = run_dir / "01_normalized.json"
    screening_path = run_dir / "02_screening_result.json"
    evidence_path = run_dir / "03_evidence_results.json"
    calculation_path = run_dir / "04_calculation_results.json"
    required = [normalized_path, screening_path, evidence_path, calculation_path]
    missing = [path.name for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"통합 handoff에 필요한 실행 결과가 없습니다: {', '.join(missing)}")

    screening = ScreeningResult.model_validate_json(screening_path.read_text(encoding="utf-8"))
    evidence_results = TypeAdapter(list[EvidenceReviewResult]).validate_json(evidence_path.read_text(encoding="utf-8"))
    calculation_results = TypeAdapter(list[CalculationResult]).validate_json(
        calculation_path.read_text(encoding="utf-8")
    )
    packages = build_review_packages(screening, evidence_results, calculation_results, run_dir.name)
    target = output_dir or run_dir / "handoffs"
    return write_handoffs(packages, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 2/3/4 결과를 Agent03/04 입력으로 변환")
    parser.add_argument("run_dir", type=Path, help="01~04 JSON 결과가 있는 run 폴더")
    parser.add_argument("--output-dir", type=Path, help="handoff 출력 폴더 (기본: run_dir/handoffs)")
    args = parser.parse_args(argv)
    paths = prepare_from_run(args.run_dir, args.output_dir)
    print(f"Agent03/04 handoff {len(paths)}건 생성: {paths[0].parent if paths else args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
