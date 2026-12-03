"""2번 계약·증빙 검토: 검토 단위, 원문 대조, 전체 흐름. 실제 LLM은 호출하지 않는다.

에이전트 판단의 검증·계산은 test_bundle_agent.py에 있다.
"""

from datetime import date

from atech_review.config import PROJECT_ROOT
from atech_review.contract_review.source_text import find_quote, has_rate, has_value
from atech_review.contract_review.unit import build_units
from atech_review.matching_schema import ContractBundle, DocumentRef, MatchBasis, MatchingResult, TxnMatch
from atech_review.schema import SourceRef, Transaction

CLOSING = date(2026, 12, 31)
PARTY = "거래처A"  # 테스트를 위해 지어낸 값 (실제 데이터 세트와 관계없음)


def txn(txn_id, amount, d):
    return Transaction(txn_id=txn_id, ledger="AR", date=d, counterparty_code="C1", counterparty_name=PARTY,
                       amount=amount, contract_no="K-1", source=SourceRef(file="l.xlsx", sheet="s", row=6))


def test_source_text_checks_quotes_amounts_and_rates():
    pages = {1: "제3조 대가\n월 1,200,000원", 2: "적용률 3%를 지급한다"}
    assert find_quote("월 1,200,000원", pages, 2) == 1  # 적힌 쪽이 틀려도 다른 쪽에서 찾는다
    assert find_quote("없는 문장", pages, 1) is None
    assert has_value("월 1,200,000원", 1_200_000) and not has_value("월 11,200,000원", 1_200_000)
    assert has_rate("적용률 3%", 0.03) and has_rate("2.5 % 적용", 0.025) and not has_rate("30%", 0.03)


def test_contract_bundle_without_transactions_is_not_reviewed():
    """거래 0건 계약 묶음은 판정할 거래가 없어 검토 단위가 되지 않는다 (사람 검토는 1번 결과로)."""
    t = txn("T1", 1, date(2026, 1, 1))
    contract = DocumentRef(file_name="c.pdf", role="contract")
    m = TxnMatch(txn_id="T1", ledger="AR", contract_no="K-1", documents=[contract], status="partial",
                 basis=[MatchBasis(method="contract_no", detail="K-1")])
    matching = MatchingResult(bundles=[
        ContractBundle(contract_no="K-1", counterparty_names=[PARTY], contract_documents=[contract],
                       transactions=[t], matches=[m]),
        ContractBundle(contract_no="K-2", contract_documents=[DocumentRef(file_name="c2.pdf", role="contract")]),
    ], total_transactions=1)
    assert [u.review_id for u in build_units([t], matching)] == ["계약 K-1"]


def _empty_ask(instructions, prompt, schema, name):
    if name == "document_facts":
        return {"kind": "evidence", "title": None, "document_no": None, "issued_date": None, "counterparties": [],
                "contract_nos": [], "term_from": None, "term_to": None, "lines": []}, 0.0
    return {"need_documents": [], "reviewed_txn_ids": [], "findings": []}, 0.0


def test_review_runs_on_raw_inputs_without_llm():
    from conftest import cached_intake

    from atech_review.contract_review.run import run_contract_review
    from atech_review.matching.run import run_matching

    data_dir = PROJECT_ROOT / "data" / "raw"
    txns = cached_intake(data_dir)
    matching, _ = run_matching(txns, data_dir, ask=_empty_ask, cache_dir=None)
    result, report = run_contract_review(txns, matching, data_dir, CLOSING, ask=_empty_ask)
    reviewed = {t for r in result.reviews for t in r.txn_ids}
    requested = {t for d in result.data_requests for t in d.txn_ids}
    assert reviewed | requested == {t.txn_id for t in txns} and report.llm_usd == 0


def test_whole_amount_wording_names_the_booked_account():
    from atech_review.contract_review.agent import _whole_to_account
    assert _whole_to_account("매출", "기장\n수취액 전액 매출, 매출원가108,000,000원")
    assert not _whole_to_account("매출", "수취액 전액 매출원가")  # 다른 계정의 일부 글자
    assert not _whole_to_account("매출", "매출 180,000,000원")
