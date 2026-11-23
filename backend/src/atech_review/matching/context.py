"""기장 상태를 거래 금액과 대조하지 않고, 원문이 지정한 계약·기간에 연결한다."""

from __future__ import annotations

from ..document_reader import normalize_match_text
from ..matching_schema import AccountingContext, DocumentFacts, MatchingResult


def attach_accounting_contexts(result: MatchingResult, facts: dict[str, DocumentFacts]) -> list[dict]:
    """확정 범위는 2번에 전달하고, 근거 부족·복수 계약·대상 없음은 사람 검토에 남긴다.

    이 연결은 거래의 발생·이행 또는 계상 여부를 판정하지 않는다. 기존 TxnMatch와
    has_evidence를 바꾸지 않으며, 금액 0·양수·미상 모두 같은 범위 검증을 거친다.
    """
    unresolved = []
    handled_files = set()
    for name, doc in facts.items():
        if doc.read_error or doc.kind == "policy":
            continue
        for line in doc.lines:
            if line.kind not in {"accounting_state", "contract_term"}:
                continue
            if line.kind == "contract_term" and doc.kind == "contract":
                continue  # 계약서 원문은 이미 계약 묶음에 있다. 자체 조건을 별도 미매칭 행으로 중복 생성하지 않는다.
            handled_files.add(name)
            problem = line.scope_error
            if not line.scope_quote:
                problem = problem or "기장 상태의 적용 범위를 확인할 원문 인용 없음"
            if not line.contract_no and not line.counterparty:
                problem = problem or "기장 상태의 대상 계약·거래처 없음"
            if bool(line.period_from) != bool(line.period_to):
                problem = problem or "적용 기간의 시작·끝 중 하나가 없음"
            if line.is_period and line.period_from > line.period_to:
                problem = problem or "적용 기간의 시작이 끝보다 늦음"
            if not line.contract_no and not line.is_period and line.scope_year is None:
                problem = problem or "계약번호 또는 거래처에 적용되는 기간·연도 근거 필요"

            candidates = []
            if not problem:
                for bundle in result.bundles:
                    keys = {bundle.contract_no}
                    for ref in bundle.contract_documents:
                        f = facts.get(ref.file_name)
                        if f:
                            keys.update(f.contract_nos)
                            if f.document_no:
                                keys.add(f.document_no)
                    if line.contract_no and line.contract_no not in keys:
                        continue
                    # 문서 전체의 거래처 목록으로 적용 범위를 넓히지 않는다.
                    if line.counterparty and normalize_match_text(line.counterparty) not in {
                        normalize_match_text(p) for p in bundle.counterparty_names
                    }:
                        continue
                    base_rows = [t for t in bundle.transactions
                            if (not line.counterparty or normalize_match_text(t.counterparty_name)
                                == normalize_match_text(line.counterparty))
                            and (line.scope_year is None or t.date.year == line.scope_year)]
                    rows = [t for t in base_rows
                            if not line.is_period or line.period_from <= t.date <= line.period_to]
                    # 미기장 기간에는 전표가 없을 수 있다. 같은 적용 연도의 계약만 확인되면
                    # 상태를 계약에 전달하되, 그 기간의 거래 ID는 빈 목록으로 보존한다.
                    unbooked_period = line.is_period and any(
                        line.period_from.year <= t.date.year <= line.period_to.year for t in base_rows)
                    explicit_term = line.kind == "contract_term" and line.contract_no and line.contract_no in keys
                    if rows or unbooked_period or explicit_term:
                        candidates.append((bundle, rows))
                if len(candidates) != 1:
                    problem = ("적용 범위에 맞는 계약·원장 거래 없음" if not candidates else
                               "같은 범위에 복수 계약이 있어 적용 계약을 확정할 수 없음")

            if problem:
                unresolved.append({"file_name": name, "line": line.model_dump(mode="json"),
                                   "reason": f"{'계약 조건' if line.kind == 'contract_term' else '기장 상태'}의 적용 범위 미확정: {problem}",
                                   "agent_reason": "거래 금액 매칭 대신 계약·기간 범위 확인 필요",
                                   "suggested_txn_ids": [], "searches": []})
                continue

            bundle, rows = candidates[0]
            basis = f"계약 {bundle.contract_no}"
            if line.scope_year is not None:
                basis += f" / 적용 연도 {line.scope_year}"
            if line.is_period:
                basis += f" / 적용 기간 {line.period_from}~{line.period_to}"
            bundle.accounting_contexts.append(AccountingContext(
                file_name=name, line=line, txn_ids=[t.txn_id for t in rows], basis=basis))

    # 행의 적용 범위가 불명확한 경우에도 위의 행별 검토에 남아 있다. 문서 전체로 중복 요청하지 않는다.
    result.unlinked_documents = [d for d in result.unlinked_documents if d.file_name not in handled_files]
    return unresolved
