"""To-Be 4: 3단계 Ready 결과만 결정론적으로 집계·비교·산출한다."""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from .calculation_schema import CalculationInput, CalculationResult
from .calculations import calculate_annual_rebate, calculate_cutoff_exposure, calculate_maintenance_limit
from .config import PROJECT_ROOT
from .evidence_schema import CalculationParameter, EvidenceFinding, EvidenceReviewResult
from .schema import Case, NormalizedData, ScreeningResult, Transaction

EXPECTED_PARAMETERS = {
    "annual_rebate": {"contract_start_date", "contract_end_date", "threshold_krw", "rate"},
    "cutoff": {"condition_satisfied_date"},
    "maintenance_limit": {"limit_krw"},
}


def _date(value: object, name: str) -> date:
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        raise ValueError(f"{name}은 YYYY-MM-DD 형식이어야 합니다.")
    return date.fromisoformat(value)


def _integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}은 정수 원 단위여야 합니다.")
    return value


def _rate(value: object, unit: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("rate는 숫자여야 합니다.")
    try:
        rate = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("rate를 숫자로 변환할 수 없습니다.") from exc
    normalized_unit = unit.strip().casefold()
    if normalized_unit in {"percent", "percentage", "%", "퍼센트", "백분율"}:
        rate /= Decimal("100")
    elif normalized_unit not in {"ratio", "decimal", "fraction", "비율", "소수"}:
        raise ValueError(f"rate 단위를 확인할 수 없습니다: {unit}")
    if not rate.is_finite() or rate < 0 or rate > 1:
        raise ValueError("정규화된 rate는 0과 1 사이여야 합니다.")
    return rate


def _parameters(result: EvidenceReviewResult) -> tuple[dict[str, CalculationParameter], list[CalculationInput]]:
    if result.review_type not in EXPECTED_PARAMETERS or result.calculation_request is None:
        raise ValueError("지원하지 않는 계산 유형 또는 계산 요청 누락")
    parameters = result.calculation_request.parameters
    by_name = {item.name: item for item in parameters}
    if len(by_name) != len(parameters) or set(by_name) != EXPECTED_PARAMETERS[result.review_type]:
        raise ValueError("필수 계산 파라미터가 일치하지 않습니다.")
    findings = {item.fact_name: item for item in result.findings}
    inputs: list[CalculationInput] = []
    for parameter in parameters:
        finding: EvidenceFinding | None = findings.get(parameter.source_fact_name)
        if finding is None or finding.value != parameter.value:
            raise ValueError(f"파라미터 출처 근거가 일치하지 않습니다: {parameter.name}")
        value = parameter.value
        unit = finding.unit
        if parameter.name == "rate":
            value = float(_rate(parameter.value, finding.unit))
            unit = "ratio"
        inputs.append(
            CalculationInput(
                name=parameter.name,
                value=value,
                unit=unit,
                source_fact_name=finding.fact_name,
                document_id=finding.document_id,
            )
        )
    return by_name, inputs


def _verify_case_transactions(case: Case, transactions: list[Transaction], ledger: str) -> None:
    if case.ledger != ledger:
        raise ValueError("Case 원장과 계산 유형이 일치하지 않습니다.")
    by_id = {item.txn_id: item for item in transactions}
    for txn_id in case.txn_ids:
        transaction = by_id.get(txn_id)
        if (
            transaction is None
            or transaction.counterparty_code != case.counterparty_code
            or transaction.ledger != ledger
        ):
            raise ValueError(f"Case와 원장 거래 연결이 일치하지 않습니다: {txn_id}")


def _completed(
    case: Case, evidence: EvidenceReviewResult, data: NormalizedData, closing_date: date
) -> CalculationResult:
    parameters, inputs = _parameters(evidence)
    document_ids = list(dict.fromkeys(item.document_id for item in inputs))
    if evidence.review_type == "annual_rebate":
        _verify_case_transactions(case, data.sales, "AR")
        ids, total, met, amount = calculate_annual_rebate(
            data.sales,
            case.counterparty_code,
            _date(parameters["contract_start_date"].value, "contract_start_date"),
            _date(parameters["contract_end_date"].value, "contract_end_date"),
            _integer(parameters["threshold_krw"].value, "threshold_krw"),
            _rate(next(item.value for item in inputs if item.name == "rate"), "ratio"),
        )
        return CalculationResult(
            case_id=case.case_id,
            counterparty_code=case.counterparty_code,
            counterparty_name=case.counterparty_name,
            review_type="annual_rebate",
            processing_status="Completed",
            method="annual_rebate",
            inputs=inputs,
            formula=f"연간 매출 {total} > 기준금액이면 연간 매출 × 리베이트율, 아니면 0",
            condition_met=met,
            calculated_amount_krw=amount,
            result_label="리베이트 산출금액",
            source_transaction_ids=ids,
            source_document_ids=document_ids,
        )
    if evidence.review_type == "cutoff":
        _verify_case_transactions(case, data.sales, "AR")
        ids, met, amount = calculate_cutoff_exposure(
            data.sales,
            case.txn_ids,
            closing_date,
            _date(parameters["condition_satisfied_date"].value, "condition_satisfied_date"),
        )
        return CalculationResult(
            case_id=case.case_id,
            counterparty_code=case.counterparty_code,
            counterparty_name=case.counterparty_name,
            review_type="cutoff",
            processing_status="Completed",
            method="cutoff_exposure",
            inputs=inputs,
            formula="거래일 <= 결산일 < 계약상 조건 충족일인 거래금액의 합계",
            condition_met=met,
            calculated_amount_krw=amount,
            result_label="검토대상 금액",
            source_transaction_ids=ids,
            source_document_ids=document_ids,
        )
    if evidence.review_type == "maintenance_limit":
        _verify_case_transactions(case, data.expenses, "AP")
        ids, total, met = calculate_maintenance_limit(
            data.expenses, case.txn_ids, _integer(parameters["limit_krw"].value, "limit_krw")
        )
        return CalculationResult(
            case_id=case.case_id,
            counterparty_code=case.counterparty_code,
            counterparty_name=case.counterparty_name,
            review_type="maintenance_limit",
            processing_status="Completed",
            method="maintenance_limit",
            inputs=inputs,
            formula=f"선택 비용 합계 {total} <= 계약 한도금액",
            condition_met=met,
            calculated_amount_krw=total,
            result_label="유지보수 비용 합계",
            source_transaction_ids=ids,
            source_document_ids=document_ids,
        )
    raise ValueError("지원하지 않는 review_type")


def _key(case: Case, evidence: EvidenceReviewResult) -> tuple[Any, ...]:
    request = evidence.calculation_request
    parameters = (
        tuple(
            sorted(
                (item.name, json.dumps(item.value, ensure_ascii=False, sort_keys=True)) for item in request.parameters
            )
        )
        if request
        else ()
    )
    txn_ids = () if evidence.review_type == "annual_rebate" else tuple(sorted(case.txn_ids))
    return case.counterparty_code, evidence.review_type, txn_ids, parameters


def run_stage4(
    screening: ScreeningResult,
    evidence_results: list[EvidenceReviewResult],
    data: NormalizedData,
) -> tuple[list[CalculationResult], dict[str, int | float]]:
    started = time.perf_counter()
    evidence_by_case = {item.case_id: item for item in evidence_results}
    if len(evidence_by_case) != len(evidence_results) or set(evidence_by_case) != {
        case.case_id for case in screening.cases
    }:
        raise ValueError("2단계 Case와 3단계 결과의 Case ID가 일치하지 않습니다.")
    results: list[CalculationResult] = []
    completed: dict[tuple[Any, ...], str] = {}
    skipped_pending = skipped_failed = skipped_duplicate = 0
    for case in screening.cases:
        evidence = evidence_by_case[case.case_id]
        if evidence.counterparty_code != case.counterparty_code or evidence.counterparty_name != case.counterparty_name:
            results.append(
                CalculationResult(
                    case_id=case.case_id,
                    counterparty_code=case.counterparty_code,
                    counterparty_name=case.counterparty_name,
                    processing_status="Failed",
                    failure_reason="2단계 Case와 3단계 결과의 거래처가 일치하지 않습니다.",
                )
            )
        elif evidence.processing_status == "Failed":
            skipped_failed += 1
            results.append(
                CalculationResult(
                    case_id=case.case_id,
                    counterparty_code=case.counterparty_code,
                    counterparty_name=case.counterparty_name,
                    processing_status="Skipped",
                    source_document_ids=evidence.linked_documents,
                    skip_reason=f"3단계 Failed: {evidence.failure_reason}",
                )
            )
        elif evidence.workflow_status == "Pending":
            skipped_pending += 1
            results.append(
                CalculationResult(
                    case_id=case.case_id,
                    counterparty_code=case.counterparty_code,
                    counterparty_name=case.counterparty_name,
                    review_type=evidence.review_type,
                    processing_status="Skipped",
                    source_document_ids=evidence.linked_documents,
                    skip_reason=f"3단계 Pending: {evidence.request_reason}",
                )
            )
        else:
            key = _key(case, evidence)
            if key in completed:
                skipped_duplicate += 1
                results.append(
                    CalculationResult(
                        case_id=case.case_id,
                        counterparty_code=case.counterparty_code,
                        counterparty_name=case.counterparty_name,
                        review_type=evidence.review_type,
                        processing_status="Skipped",
                        duplicate_of_case_id=completed[key],
                        skip_reason=f"동일 계산을 이미 완료한 Case 참조: {completed[key]}",
                    )
                )
            else:
                try:
                    results.append(_completed(case, evidence, data, screening.closing_date))
                    completed[key] = case.case_id
                except (KeyError, TypeError, ValueError) as exc:
                    results.append(
                        CalculationResult(
                            case_id=case.case_id,
                            counterparty_code=case.counterparty_code,
                            counterparty_name=case.counterparty_name,
                            review_type=evidence.review_type,
                            processing_status="Failed",
                            source_document_ids=evidence.linked_documents,
                            failure_reason=f"4단계 계산 입력 오류: {exc}",
                        )
                    )
    return results, {
        "total_cases": len(results),
        "completed": sum(item.processing_status == "Completed" for item in results),
        "skipped": sum(item.processing_status == "Skipped" for item in results),
        "skipped_pending": skipped_pending,
        "skipped_upstream_failed": skipped_failed,
        "skipped_duplicate": skipped_duplicate,
        "failed": sum(item.processing_status == "Failed" for item in results),
        "seconds": round(time.perf_counter() - started, 2),
    }


def _read(path: Path, adapter: TypeAdapter[Any]) -> Any:
    if not path.is_file():
        raise FileNotFoundError(f"필수 입력 파일을 찾을 수 없습니다: {path}")
    return adapter.validate_json(path.read_text(encoding="utf-8"))


def _write(path: Path, value: Any) -> None:
    payload = [item.model_dump(mode="json") for item in value] if isinstance(value, list) else value
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A테크 결산검토 To-Be 4 계산")
    parser.add_argument("--run-dir", required=True, help="3단계 결과가 있는 실행 폴더")
    args = parser.parse_args(argv)
    run_dir = (Path(args.run_dir) if Path(args.run_dir).is_absolute() else PROJECT_ROOT / args.run_dir).resolve()
    data = _read(run_dir / "01_normalized.json", TypeAdapter(NormalizedData))
    screening = _read(run_dir / "02_screening_result.json", TypeAdapter(ScreeningResult))
    evidence = _read(run_dir / "03_evidence_results.json", TypeAdapter(list[EvidenceReviewResult]))
    results, stats = run_stage4(screening, evidence, data)
    _write(run_dir / "04_calculation_results.json", results)
    _write(run_dir / "04_run_log.json", {"run_dir": str(run_dir), "stage": "calculation", **stats})
    print(
        f"[4] 계산 완료: 전체 {stats['total_cases']}건 · 완료 {stats['completed']}건 · "
        f"건너뜀 {stats['skipped']}건 · 실패 {stats['failed']}건"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
