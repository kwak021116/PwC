from __future__ import annotations

import os
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook
from pypdf import PdfReader

from atech_review.evidence_schema import REQUIRED_REQUIREMENTS

from .models import (
    AccountingReviewDraft,
    CalculationBundle,
    ControlCheck,
    EvidenceReviewInput,
    ReviewPackage,
    stage2_finding_id,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SOURCE_DIR = PROJECT_ROOT / "data" / "raw"


def _normalise_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _decimal(value: object, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label}이 숫자가 아닙니다: {value!r}") from None
    if not result.is_finite():
        raise ValueError(f"{label}은 유한한 숫자여야 합니다.")
    return result


def _amount(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _rate_matches_quote(value: str, unit: str, quote: str) -> bool:
    """Check an extracted rate against percentages in its cited source excerpt."""
    value_text = value.strip().replace(",", "")
    value_is_percent = value_text.endswith("%")
    if value_is_percent:
        value_text = value_text[:-1].strip()
    try:
        extracted = Decimal(value_text)
    except InvalidOperation:
        return False

    ratio_unit = "ratio" in unit.casefold() or "비율" in unit
    expected_percent = extracted * 100 if ratio_unit and not value_is_percent and abs(extracted) <= 1 else extracted
    source_percents = [
        Decimal(match.replace(",", "."))
        for match in re.findall(r"(\d+(?:[.,]\d+)?)\s*(?:%|퍼센트|프로)", quote)
    ]
    return expected_percent in source_percents


def _read_reference_source(filename: str, kind: str, page_number: int | None,
                           sheet: str | None, row: int | None) -> str | None:
    """Read only a basename from the configured raw-data folder; never trust client paths."""
    root = Path(
        os.getenv("ATECH_RUN_SOURCE_DIR") or os.getenv("ATECH_SOURCE_DIR", str(DEFAULT_SOURCE_DIR))
    ).resolve()
    candidate = (root / Path(filename.replace("\\", "/")).name).resolve()
    if candidate.parent != root or not candidate.is_file():
        return None
    try:
        if kind == "PDF" and page_number is not None:
            pages = PdfReader(str(candidate)).pages
            if page_number > len(pages):
                return None
            return pages[page_number - 1].extract_text() or ""
        if kind == "XLSX" and sheet and row is not None:
            workbook = load_workbook(candidate, read_only=True, data_only=True)
            try:
                if sheet not in workbook.sheetnames:
                    return None
                values = next(workbook[sheet].iter_rows(min_row=row, max_row=row, values_only=True), ())
                return " | ".join(str(value) for value in values if value is not None)
            finally:
                workbook.close()
    except Exception:  # Source parser errors should become a failed trace check, not bypass review.
        return None
    return None


def _calculation_expected(item, package: ReviewPackage) -> tuple[int | float, str]:
    if not item.formula or not item.formula.strip():
        raise ValueError("Code 계산식(formula)이 누락되었습니다.")
    case_transactions = {row.txn_id: row.amount for row in package.case.transactions}
    txn_ids = item.source_transaction_ids
    unknown = sorted(set(txn_ids) - set(case_transactions))
    if unknown:
        raise ValueError(f"Case에 없는 전표를 참조합니다: {', '.join(unknown)}")
    if len(txn_ids) != len(set(txn_ids)):
        raise ValueError("source_transaction_ids에 중복 전표가 있습니다.")

    inputs = item.inputs
    prior = {}
    for previous in package.calculation.results:
        if previous.calculation_id == item.calculation_id:
            break
        if previous.status == "Completed":
            prior[previous.calculation_id] = previous.result
    for path, calculation_id in item.input_calculation_ids.items():
        if calculation_id not in prior:
            raise ValueError(f"계산 입력 {path}가 앞선 Completed 계산을 참조하지 않음: {calculation_id}")
        actual_input = inputs
        try:
            for key in path.split("."):
                actual_input = actual_input[int(key)] if isinstance(actual_input, list) else actual_input[key]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"계산 입력 참조 경로가 없음: {path}") from exc
        if _decimal(actual_input, path) != _decimal(prior[calculation_id], calculation_id):
            raise ValueError(f"계산 입력 {path}가 참조한 선행 결과 {calculation_id}와 다름")
    if item.operation == "sum_transactions":
        if not txn_ids:
            raise ValueError("합계 계산인데 source_transaction_ids가 비어 있습니다.")
        return sum(case_transactions[txn_id] for txn_id in txn_ids), "Case 원장 행 합계"

    if item.operation == "multiply":
        factors = inputs.get("factors")
        if not isinstance(factors, list) or len(factors) < 2:
            raise ValueError("multiply는 inputs.factors에 두 개 이상의 수가 필요합니다.")
        product = Decimal("1")
        for index, factor in enumerate(factors):
            product *= _decimal(factor, f"factors[{index}]")
        return _amount(product), "입력 factors의 곱"

    if item.operation in {"percentage_of", "threshold_percentage"}:
        base = _decimal(inputs.get("base_amount"), "base_amount")
        rate = _decimal(inputs.get("rate"), "rate")
        if base != base.to_integral_value():
            raise ValueError("base_amount는 원 단위 정수여야 합니다.")
        if rate < 0 or rate > 1:
            raise ValueError("rate는 0과 1 사이 소수여야 합니다 (예: 3%는 0.03).")
        if txn_ids and int(base) != sum(case_transactions[txn_id] for txn_id in txn_ids):
            raise ValueError("base_amount가 참조된 Case 전표 합계와 다릅니다.")
        base_calculation_id = inputs.get("base_calculation_id")
        if base_calculation_id:
            current_index = next(
                (index for index, result in enumerate(package.calculation.results)
                 if result.calculation_id == item.calculation_id),
                len(package.calculation.results),
            )
            base_calculations = {
                result.calculation_id: result.result
                for result in package.calculation.results[:current_index]
                if result.status == "Completed"
            }
            if base_calculation_id not in base_calculations:
                raise ValueError(f"base_calculation_id가 앞선 Completed 계산 결과에 없습니다: {base_calculation_id}")
            if _decimal(base, "base_amount") != _decimal(
                base_calculations[base_calculation_id], f"{base_calculation_id}.result"
            ):
                raise ValueError("base_amount가 참조된 선행 Calculation 결과와 다릅니다.")
        if not txn_ids and not base_calculation_id:
            raise ValueError("base_amount의 출처로 전표 ID 또는 base_calculation_id가 필요합니다.")
        if item.operation == "threshold_percentage":
            threshold = _decimal(inputs.get("threshold_amount"), "threshold_amount")
            meets = base >= threshold if inputs.get("threshold_inclusive", False) else base > threshold
            if not meets:
                return 0, "기준금액 미충족으로 0원"
        return _amount(base * rate), "base_amount × rate"

    def value(name):
        return _decimal(inputs.get(name), name)

    op = item.operation
    if op == "source_value":
        return _amount(value("a")), "출처 금액 재확인"
    if op in {"divide", "subtract"}:
        a, b = value("a"), value("b")
        if op == "divide" and not b:
            raise ValueError("0으로 나눌 수 없습니다.")
        return _amount(a / b if op == "divide" else a - b), "입력값 독립 재계산"
    if op in {"add", "allocate"}:
        factors = inputs.get("factors") or []
        values = [_decimal(v, "factor") for v in factors]
        if op == "add" and len(values) >= 2:
            return _amount(sum(values)), "합계 재계산"
        if op == "allocate" and len(values) == 3 and values[2] > 0 and 0 <= values[1] <= values[2]:
            return _amount(values[0] * values[1] / values[2]), "비례 배분 재계산"
        raise ValueError("합계 또는 배분 입력값이 잘못되었습니다.")
    if op == "present_value":
        pay, rate, periods = value("payment"), value("rate"), value("periods")
        if periods != periods.to_integral_value() or not 0 < periods <= 10000 or rate <= -1:
            raise ValueError("현재가치 할인율·기간이 잘못되었습니다.")
        begin = inputs.get("timing") == "begin"
        return _amount(pay * sum(Decimal(1) / (1 + rate) ** (k - begin)
                                 for k in range(1, int(periods) + 1))), "현재가치 독립 재계산"
    if op == "effective_interest":
        start, elapsed = value("start_amount"), value("elapsed")
        if elapsed != elapsed.to_integral_value() or not 0 <= elapsed <= 10000:
            raise ValueError("경과 기간이 잘못되었습니다.")
        if inputs.get("rate") is not None:
            rate = value("rate")
        else:
            periods, end = value("periods"), value("end_amount")
            if start <= 0 or periods <= 0 or end <= 0 or elapsed > periods:
                raise ValueError("유효이자율 산정 입력값이 잘못되었습니다.")
            rate = Decimal(str((float(end) / float(start)) ** (1 / int(periods)) - 1))
        if rate <= -1:
            raise ValueError("이자율이 잘못되었습니다.")
        return _amount(start * ((1 + rate) ** int(elapsed) - 1)), "유효이자 독립 재계산"
    if op == "lower_of_cost_nrv":
        loss = max(Decimal(0), value("unit_cost") - (value("unit_price") - value("unit_selling_cost")))
        return _amount(value("quantity") * loss), "순실현가능가치 독립 재계산"
    if op == "recoverable_shortfall":
        return _amount(max(Decimal(0), value("balance") - value("recoverable"))), "회수가능액 차이 재계산"
    if op == "expected_value":
        outcomes = inputs.get("outcomes") or []
        pairs = [(_decimal(o.get("probability"), "probability"), _decimal(o.get("amount"), "amount")) for o in outcomes]
        if not pairs or any(not 0 <= p <= 1 for p, _ in pairs) or abs(sum(p for p, _ in pairs) - 1) > Decimal("0.0001"):
            raise ValueError("확률이 유효하지 않습니다.")
        quantity = value("quantity") if inputs.get("quantity") is not None else Decimal(1)
        return _amount(quantity * sum(p * a for p, a in pairs)), "기대값 독립 재계산"
    raise ValueError("검증할 수 없는 calculation operation입니다.")


def evidence_checks(evidence: EvidenceReviewInput, case=None) -> list[ControlCheck]:
    checks: list[ControlCheck] = []
    for ref in evidence.references:
        # Verify against the local original whenever available. Handoff-provided
        # source_text is useful context, but cannot authenticate itself.
        source_text = _read_reference_source(
            ref.filename, ref.kind, ref.page_number, ref.sheet, ref.row
        )
        if source_text is None:
            supplied_text_matches = (
                ref.source_text is not None
                and _normalise_text(ref.quote) in _normalise_text(ref.source_text)
            )
            checks.append(ControlCheck(
                code=f"EVIDENCE_SOURCE:{ref.reference_id}",
                label="원문 인용 확인",
                passed=False if ref.source_text is not None and not supplied_text_matches else None,
                message=(
                    "전달된 추출 텍스트와 인용문이 서로 다릅니다."
                    if ref.source_text is not None and not supplied_text_matches
                    else "전달된 추출 텍스트에서는 인용문을 찾았지만, 지정 원본 파일과 대조되지 않아 진위를 확인할 수 없습니다."
                    if ref.source_text is not None
                    else "원본 파일을 찾을 수 없어 인용문을 독립 검증할 수 없습니다."
                ),
                references=[ref.reference_id],
            ))
            continue
        quote_found = _normalise_text(ref.quote) in _normalise_text(source_text)
        checks.append(ControlCheck(
            code=f"EVIDENCE_SOURCE:{ref.reference_id}",
            label="원문 인용 확인",
            passed=quote_found,
            message="인용문이 해당 원문 위치에 있습니다." if quote_found else "인용문이 원문 텍스트와 일치하지 않습니다.",
            references=[ref.reference_id],
        ))

    ref_ids = {ref.reference_id for ref in evidence.references}
    condition_refs_ok = all(set(c.evidence_reference_ids).issubset(ref_ids) for c in evidence.conditions)
    checks.append(ControlCheck(
        code="EVIDENCE_CONDITION_LINKS",
        label="추출 조건 근거 연결",
        passed=condition_refs_ok,
        message="모든 추출 조건이 실제 Evidence reference를 가리킵니다." if condition_refs_ok
        else "Evidence가 없는 추출 조건이 있습니다.",
        references=[c.condition_id for c in evidence.conditions],
    ))

    if evidence.review_type == "maintenance_limit":
        scope_requirement = next(
            (item for item in evidence.requirements if item.key == "work_scope_match"), None
        )
        refs_by_id = {item.reference_id: item for item in evidence.references}
        scope_refs = [
            refs_by_id[reference_id]
            for reference_id in (scope_requirement.evidence_reference_ids if scope_requirement else [])
            if reference_id in refs_by_id
        ]
        contract_scope_refs = [item for item in scope_refs if item.section == "contract_work_scope"]
        completed_scope_refs = [item for item in scope_refs if item.section == "completed_work_scope"]
        amount_refs = [item for item in evidence.references if item.section == "completed_work_amounts"]
        line_pattern = re.compile(r"\bLine\s*[-#]?\s*(\d+)\b", re.IGNORECASE)
        contract_lines = {
            line
            for item in contract_scope_refs
            for line in line_pattern.findall(" ".join([item.quote, item.summary]))
        }
        completed_lines = [
            line
            for item in completed_scope_refs
            for line in line_pattern.findall(" ".join([item.quote, item.summary]))
        ]
        scope_errors: list[str] = []
        if scope_requirement is None or not scope_requirement.satisfied:
            scope_errors.append("work_scope_match requirement가 충족되지 않았습니다.")
        if not contract_lines:
            scope_errors.append("계약서 Line/설비 범위 인용이 없습니다.")
        if not completed_scope_refs:
            scope_errors.append("완료보고서 Line/설비 범위 인용이 없습니다.")
        if len(completed_lines) != len(completed_scope_refs):
            scope_errors.append("완료보고서마다 Line 번호 하나를 확인할 수 없습니다.")
        if len(completed_lines) != len(set(completed_lines)):
            scope_errors.append("완료보고서의 Line 번호가 중복됩니다.")
        outside_contract = sorted(set(completed_lines) - contract_lines)
        if outside_contract:
            scope_errors.append("계약 범위 밖 Line=" + ", ".join(outside_contract))
        if len(completed_scope_refs) != len(amount_refs):
            scope_errors.append("Line별 완료보고서와 완료 금액 Evidence 수가 다릅니다.")
        for scope_ref in completed_scope_refs:
            if not any(
                amount_ref.filename == scope_ref.filename
                and amount_ref.page_number == scope_ref.page_number
                for amount_ref in amount_refs
            ):
                scope_errors.append(
                    f"{scope_ref.filename} p.{scope_ref.page_number}에서 Line 범위와 금액 근거가 연결되지 않습니다."
                )
        if case is not None and len(completed_scope_refs) != len(case.transactions):
            scope_errors.append(
                f"완료보고서 수({len(completed_scope_refs)})와 Case 전표 수({len(case.transactions)})가 다릅니다."
            )
        checks.append(ControlCheck(
            code="MAINTENANCE_SCOPE_MATCH",
            label="계약 작업범위와 Line별 완료보고서 대조",
            passed=not scope_errors,
            message=("계약 범위의 각 Line에 완료보고서와 금액 근거가 연결됩니다."
                     if not scope_errors else "; ".join(scope_errors)),
            references=[item.reference_id for item in [*contract_scope_refs, *completed_scope_refs, *amount_refs]],
        ))

    references_by_id = {ref.reference_id: ref for ref in evidence.references}
    for condition in evidence.conditions:
        if "rate" not in condition.name.casefold() and "율" not in condition.name:
            continue
        unit_match = re.search(r"unit=([^)]*)", condition.interpretation)
        unit = unit_match.group(1).strip() if unit_match else ""
        refs = [
            references_by_id[ref_id]
            for ref_id in condition.evidence_reference_ids
            if ref_id in references_by_id
        ]
        matching = any(_rate_matches_quote(condition.value, unit, ref.quote) for ref in refs)
        checks.append(ControlCheck(
            code=f"EVIDENCE_RATE_VALUE:{condition.condition_id}",
            label=f"계약 비율 값과 인용 일치 · {condition.name}",
            passed=matching,
            message=("추출 비율이 인용문에 기재된 비율과 일치합니다."
                     if matching else "추출 비율이 인용문에 있는 퍼센트와 일치하지 않습니다."),
            references=[condition.condition_id, *condition.evidence_reference_ids],
        ))
    return checks


def calculation_checks(bundle: CalculationBundle, package: ReviewPackage) -> list[ControlCheck]:
    if bundle.status == "Failed":
        return [ControlCheck(
            code="CALC_BUNDLE",
            label="Code 계산 실행 상태",
            passed=False,
            message="Stage 4 Code 계산이 Failed 상태입니다.",
        )]
    if bundle.status == "Skipped":
        passed = not bundle.required
        return [ControlCheck(
            code="CALC_BUNDLE",
            label="Code 계산 실행 상태",
            passed=passed,
            message=("이 Case에는 계산이 필요하지 않아 Skipped 처리되었습니다." if passed
                     else "계산이 필요한 Case인데 Stage 4 계산이 Skipped 상태입니다."),
        )]
    if bundle.required and not bundle.results:
        return [ControlCheck(
            code="CALC_BUNDLE",
            label="Code 계산 실행 상태",
            passed=False,
            message="계산이 필요한데 결과가 없습니다.",
        )]

    checks = [ControlCheck(
        code="CALC_BUNDLE",
        label="Code 계산 실행 상태",
        passed=True,
        message=f"Completed 계산 {len(bundle.results)}건을 검산합니다.",
    )]
    evidence_ids = {ref.reference_id for ref in package.evidence_review.references}
    for item in bundle.results:
        invalid_evidence_refs = sorted(set(item.evidence_reference_ids) - evidence_ids)
        needs_contract_basis = item.operation in {"percentage_of", "threshold_percentage"}
        evidence_link_ok = not invalid_evidence_refs and (not needs_contract_basis or bool(item.evidence_reference_ids))
        checks.append(ControlCheck(
            code=f"CALC_EVIDENCE_LINKS:{item.calculation_id}",
            label=f"계산 조건 Evidence 연결 · {item.name}",
            passed=evidence_link_ok,
            message=(
                "계산에 사용한 비율·기준 조건이 실제 Evidence ID에 연결됩니다."
                if evidence_link_ok
                else "비율/임계값 계산에 계약 Evidence ID가 없거나 존재하지 않는 Evidence를 참조합니다."
                if not invalid_evidence_refs
                else "계산이 없는 Evidence ID를 참조합니다: " + ", ".join(invalid_evidence_refs)
            ),
            references=[item.calculation_id, *item.evidence_reference_ids],
        ))
        if package.evidence_review.review_type == "maintenance_limit":
            try:
                limit = _decimal(item.inputs.get("limit_krw"), "limit_krw")
                amount = _decimal(item.result, "maintenance result")
                expected_condition = amount <= limit
                condition_ok = (
                    item.operation == "sum_transactions"
                    and isinstance(item.inputs.get("condition_met"), bool)
                    and item.inputs["condition_met"] is expected_condition
                    and amount == amount.to_integral_value()
                )
                condition_message = (
                    f"계약한도 조건 재검산: {amount:,} <= {limit:,} → {expected_condition}"
                    if condition_ok else
                    "계약 한도, 집계 금액 또는 Stage 4 condition_met 값이 맞지 않습니다."
                )
            except (ValueError, TypeError):
                condition_ok = False
                condition_message = "유지보수 계약 한도 또는 계산 결과가 누락/비정상입니다."
            checks.append(ControlCheck(
                code=f"MAINTENANCE_LIMIT_CONDITION:{item.calculation_id}",
                label="유지보수 합계와 계약한도 조건 대조",
                passed=condition_ok,
                message=condition_message,
                references=[item.calculation_id, *item.evidence_reference_ids],
            ))
        if item.status != "Completed":
            checks.append(ControlCheck(
                code=f"CALC_RESULT:{item.calculation_id}",
                label=f"계산 결과 확인 · {item.name}",
                passed=not bundle.required and item.status == "Skipped",
                message=f"계산 상태가 {item.status}입니다.",
                references=[item.calculation_id],
            ))
            continue
        try:
            expected, method = _calculation_expected(item, package)
            actual = _decimal(item.result, "result")
            matches = actual == Decimal(str(expected))
            message = (f"계산 재검산 일치: {method} = {expected:,} {item.result_unit or ''}" if matches
                       else f"계산 재검산 불일치: 예상 {expected:,}, 입력 결과 {item.result!r}")
            checks.append(ControlCheck(
                code=f"CALC_RESULT:{item.calculation_id}",
                label=f"계산 결과 확인 · {item.name}",
                passed=matches,
                message=message,
                references=[item.calculation_id, *item.source_transaction_ids],
            ))
        except ValueError as error:
            checks.append(ControlCheck(
                code=f"CALC_RESULT:{item.calculation_id}",
                label=f"계산 결과 확인 · {item.name}",
                passed=False,
                message=str(error),
                references=[item.calculation_id, *item.source_transaction_ids],
            ))
    return checks


def deterministic_control_checks(package: ReviewPackage, draft: AccountingReviewDraft) -> list[ControlCheck]:
    checks = [ControlCheck(
        code="CASE_ID_MATCH",
        label="Case 식별자 일치",
        passed=draft.case_id == package.case.case_id,
        message=("초안이 입력 Case와 일치합니다." if draft.case_id == package.case.case_id
                 else f"입력 {package.case.case_id}, 초안 {draft.case_id}"),
    )]

    evidence_ids = {ref.reference_id for ref in package.evidence_review.references}
    calc_ids = {row.calculation_id for row in package.calculation.results if row.status == "Completed"}
    bad_refs = []
    for ref in draft.basis_references:
        valid = evidence_ids if ref.reference_type == "Evidence" else calc_ids
        if ref.reference_id not in valid:
            bad_refs.append(f"{ref.reference_type}:{ref.reference_id}")
    checks.append(ControlCheck(
        code="BASIS_REFERENCES_EXIST",
        label="의견 근거 ID 확인",
        passed=not bad_refs,
        message=("모든 인용 ID가 입력 자료에 존재합니다." if not bad_refs
                 else "없는 근거 ID: " + ", ".join(bad_refs)),
        references=bad_refs,
    ))

    cited_evidence = any(ref.reference_type == "Evidence" for ref in draft.basis_references)
    calc_refs = [ref for ref in draft.basis_references if ref.reference_type == "Calculation"]
    required_refs_present = (
        (package.evidence_review.status != "Sufficient" or cited_evidence)
        and (not package.calculation.required or bool(calc_refs))
    )
    checks.append(ControlCheck(
        code="REQUIRED_BASIS_TYPES_CITED",
        label="필수 증빙·계산 종류 인용 여부",
        passed=required_refs_present,
        message=("필요한 근거 종류를 모두 인용했습니다." if required_refs_present else
                 "Evidence가 충분한 의견은 Evidence ID를, 계산이 필요한 의견은 Calculation ID를 인용해야 합니다."),
        references=[ref.reference_id for ref in draft.basis_references],
    ))

    requirement_errors: list[str] = []
    evidence = package.evidence_review
    if evidence.status == "Sufficient":
        if evidence.review_type is None:
            requirement_errors.append("Stage 3 review_type 누락")
        else:
            expected_requirements = set(REQUIRED_REQUIREMENTS[evidence.review_type])
            actual_keys = [item.key for item in evidence.requirements]
            if len(actual_keys) != len(set(actual_keys)):
                requirement_errors.append("Stage 3 Requirement key 중복")
            if set(actual_keys) != expected_requirements:
                requirement_errors.append(
                    f"Requirement 구성 불일치: expected={sorted(expected_requirements)}, actual={sorted(actual_keys)}"
                )
            unsatisfied = sorted(item.key for item in evidence.requirements if not item.satisfied)
            if unsatisfied:
                requirement_errors.append("미충족 Requirement=" + ", ".join(unsatisfied))
    checks.append(ControlCheck(
        code="STAGE3_REQUIRED_EVIDENCE_POLICY",
        label="Stage 3 필수 증빙 정책 및 충족 여부",
        passed=not requirement_errors,
        message=("Sufficient 판정이 검토 유형별 필수 Requirement 구성과 일치합니다."
                 if not requirement_errors else "; ".join(requirement_errors)),
        references=[
            reference_id
            for item in evidence.requirements
            for reference_id in item.evidence_reference_ids
        ],
    ))

    # Every Stage 2 signal must have an auditable disposition before a sufficient-
    # evidence case can be finalized. docs_to_check remains a retrieval hint; it is
    # not itself a list of mandatory evidence items.
    expected_finding_ids = {
        stage2_finding_id(package.case.case_id, index)
        for index, _ in enumerate(package.case.findings, start=1)
    }
    assessments = draft.finding_assessments
    assessed_ids = [item.finding_id for item in assessments]
    completed_calc_ids = {
        item.calculation_id for item in package.calculation.results if item.status == "Completed"
    }
    finding_link_errors: list[str] = []
    if package.evidence_review.status == "Sufficient":
        if len(assessed_ids) != len(set(assessed_ids)):
            finding_link_errors.append("Agent03 finding_id 중복")
        missing_findings = sorted(expected_finding_ids - set(assessed_ids))
        unknown_findings = sorted(set(assessed_ids) - expected_finding_ids)
        if missing_findings:
            finding_link_errors.append("평가 누락=" + ", ".join(missing_findings))
        if unknown_findings:
            finding_link_errors.append("입력에 없는 finding_id=" + ", ".join(unknown_findings))
        for item in assessments:
            invalid_evidence = sorted(set(item.evidence_reference_ids) - evidence_ids)
            invalid_calcs = sorted(set(item.calculation_ids) - completed_calc_ids)
            if invalid_evidence:
                finding_link_errors.append(f"{item.finding_id}의 잘못된 Evidence ID=" + ", ".join(invalid_evidence))
            if invalid_calcs:
                finding_link_errors.append(f"{item.finding_id}의 잘못된 Calculation ID=" + ", ".join(invalid_calcs))
            if item.disposition == "Resolved" and not (item.evidence_reference_ids or item.calculation_ids):
                finding_link_errors.append(f"{item.finding_id} 해소 근거 ID 없음")
            if not item.rationale.strip():
                finding_link_errors.append(f"{item.finding_id} 판단 이유 없음")
    else:
        # Pending is a deliberate stop before accounting conclusions. It must not
        # fabricate a completed resolution map from incomplete evidence.
        if assessments:
            finding_link_errors.append("Evidence 부족 상태에서 finding 해소를 확정함")
    checks.append(ControlCheck(
        code="STAGE2_FINDING_ASSESSMENTS",
        label="Stage 2 경고별 검토·근거 연결",
        passed=not finding_link_errors,
        message=("각 Stage 2 경고가 입력 Case와 근거 ID에 연결됩니다."
                 if not finding_link_errors else "; ".join(finding_link_errors)),
        references=[
            reference_id
            for item in assessments
            for reference_id in [*item.evidence_reference_ids, *item.calculation_ids]
        ],
    ))

    unresolved_findings = [item.finding_id for item in assessments if item.disposition == "Unresolved"]
    closed_resolution_ok = (
        draft.status != "Closed"
        or (
            not finding_link_errors
            and not unresolved_findings
            and not draft.remaining_accounting_questions
            and not draft.uncertainties
            and not draft.accountant_decision_required
        )
    )
    checks.append(ControlCheck(
        code="CLOSED_FINDINGS_RESOLVED",
        label="종결 전 주요 경고 해소 여부",
        passed=closed_resolution_ok,
        message=("종결 전에 모든 주요 경고가 근거로 해소됐고 남은 회계 판단 질문이 없습니다."
                 if closed_resolution_ok else
                 "미해결 finding, 회계사 판단 질문, 불확실성 또는 사람 판단 요청이 남아 있어 Closed 처리할 수 없습니다: "
                 + ", ".join([*unresolved_findings, *draft.remaining_accounting_questions, *draft.uncertainties]
                              or (["accountant_decision_required=true"] if draft.accountant_decision_required else []))),
        references=[
            reference_id
            for item in assessments
            if item.disposition == "Unresolved"
            for reference_id in [*item.evidence_reference_ids, *item.calculation_ids]
        ],
    ))

    review_question_ok = draft.status != "Review" or bool(draft.remaining_accounting_questions)
    checks.append(ControlCheck(
        code="REVIEW_QUESTION_DOCUMENTED",
        label="회계사 검토가 필요한 구체 쟁점 기록",
        passed=review_question_ok,
        message=("회계사 판단이 필요한 질문이 구체적으로 기록됐습니다."
                 if review_question_ok else
                 "Review 상태인데 회계사에게 판단을 요청할 구체 쟁점이 없습니다."),
    ))

    evidence = package.evidence_review.status
    status_ok = True
    if evidence != "Sufficient":
        status_ok = draft.risk == "Not Assessed" and draft.evidence == "Insufficient" and draft.status == "Pending"
    elif draft.status == "Pending":
        status_ok = False
    elif draft.status == "Closed":
        status_ok = (
            draft.risk == "Low"
            and draft.evidence == "Sufficient"
            and not package.evidence_review.missing_items
            and not draft.uncertainties
        )
    else:
        status_ok = draft.evidence == "Sufficient" and draft.risk in {"High", "Low"}
    checks.append(ControlCheck(
        code="STATUS_EVIDENCE_RISK_CONSISTENCY",
        label="Risk·Evidence·Status 일관성",
        passed=status_ok,
        message=(f"입력 Evidence={evidence}, 결과 Risk={draft.risk}/Evidence={draft.evidence}/Status={draft.status}"),
    ))

    human_gate_ok = draft.accountant_decision_required == (draft.status != "Closed")
    checks.append(ControlCheck(
        code="HUMAN_DECISION_GATE",
        label="회계사 판단 연결 여부",
        passed=human_gate_ok,
        message=("Review/Pending은 사람 판단이 필요하고 Closed는 승인 대상이 아닙니다." if human_gate_ok
                 else f"Status={draft.status}, accountant_decision_required={draft.accountant_decision_required}"),
    ))

    decision_request_pattern = re.compile(
        r"(?:회계처리|회계\s*반영|분개|수익\s*인식|리베이트).{0,40}(?:반영\s*여부|최종\s*확인|판단\s*요청|확인\s*요청|승인\s*요청)"
        r"|(?:회계사|담당자).{0,35}(?:판단\s*요청|확인\s*요청|검토\s*요청|승인\s*요청)",
        re.IGNORECASE,
    )
    action_requests_decision = bool(decision_request_pattern.search(" ".join([draft.action, draft.opinion])))
    action_status_ok = not (draft.status == "Closed" and action_requests_decision)
    checks.append(ControlCheck(
        code="ACTION_STATUS_CONSISTENCY",
        label="Action과 종결 상태 일관성",
        passed=action_status_ok,
        message=("Action이 종결 상태와 모순되지 않습니다." if action_status_ok else
                 "Action/의견이 회계처리 반영 여부의 확인 또는 회계사 판단을 요청하므로 Closed가 될 수 없습니다."),
    ))

    # A numerical recomputation cannot detect a draft that describes a different
    # contractual base (for example, saying "3% of the excess" when the contract
    # says 3% of total annual purchases). Catch explicit contradictions before
    # the Agent04 result can be passed through.
    references_by_id = {ref.reference_id: ref for ref in package.evidence_review.references}
    whole_base_pattern = re.compile(
        r"(?:전체|총)\s*(?:(?:해당\s*연도|연간)\s*)?(?:(?:연간|누적)\s*)?(?:구매|매출)\s*금액"
        r"|(?:entire|total|whole)\s+(?:annual\s+)?(?:purchase|sales)\s+amount",
        re.IGNORECASE,
    )
    excess_as_base_pattern = re.compile(
        r"(?:초과분(?:의|을|만|에|으로|기준)|초과\s*금액(?:의|을|만|에)|초과액(?:의|을|만|에)"
        r"|기준(?:금액)?을?\s*초과한\s*금액(?:의|을|만|에))"
        r"|(?:excess\s+amount(?:\s+only)?(?:\s+(?:is|of|at|receives))?"
        r"|amount\s+above\s+the\s+threshold(?:\s+only)?)",
        re.IGNORECASE,
    )
    excess_negation_pattern = re.compile(
        r"(?:초과분|초과\s*금액|초과액|초과한\s*금액).{0,20}(?:아니|않|not)",
        re.IGNORECASE,
    )
    draft_text = " ".join(
        [draft.issue, draft.opinion, draft.action, *draft.uncertainties]
    )
    for item in package.calculation.results:
        if item.status != "Completed" or item.operation != "threshold_percentage":
            continue
        source_quotes = [
            references_by_id[reference_id].quote
            for reference_id in item.evidence_reference_ids
            if reference_id in references_by_id
        ]
        if not any(whole_base_pattern.search(quote) for quote in source_quotes):
            continue
        excess_is_claimed_as_base = any(
            not excess_negation_pattern.search(
                draft_text[max(0, match.start() - 20):min(len(draft_text), match.end() + 24)]
            )
            for match in excess_as_base_pattern.finditer(draft_text)
        )
        checks.append(ControlCheck(
            code=f"CALC_BASE_SCOPE:{item.calculation_id}",
            label=f"계약상 계산 기준과 의견 일치 · {item.name}",
            passed=not excess_is_claimed_as_base,
            message=(
                "계약은 전체 연간 구매·매출 금액을 계산 기준으로 명시합니다. 의견에서 초과분만을 계산 기준으로 설명했습니다."
                if excess_is_claimed_as_base
                else "계약에 명시된 전체 구매·매출 금액 기준과 의견 사이에 초과분 계산이라는 명시적 모순이 없습니다."
            ),
            references=[item.calculation_id, *item.evidence_reference_ids],
        ))

    return checks
