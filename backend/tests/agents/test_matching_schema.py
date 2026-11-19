"""1번 매칭 결과 스키마: 상태 규칙과 전수 커버리지 검증."""

from datetime import date

import pytest
from pydantic import ValidationError

from atech_review.config import PROJECT_ROOT, load_yaml
from atech_review.matching_schema import (
    Conflict,
    ContractBundle,
    DocumentRef,
    MatchBasis,
    MatchingResult,
    TxnMatch,
)
from atech_review.normalize import load_ledger
from atech_review.schema import SourceRef, Transaction

CONTRACT = DocumentRef(file_name="c.pdf", page=1, role="contract", document_no="K-1")
EVIDENCE = DocumentRef(file_name="e.pdf", page=1, role="evidence")
POLICY = DocumentRef(file_name="p.pdf", page=1, role="policy")
BASIS = [MatchBasis(method="link_table", detail="연결표 2행")]


def _txn(txn_id: str, contract_no: str | None = "K-1") -> Transaction:
    return Transaction(
        txn_id=txn_id, ledger="AR", date=date(2026, 1, 5), counterparty_code="C1",
        counterparty_name="거래처", amount=100, contract_no=contract_no,
        source=SourceRef(file="l.xlsx", sheet="s", row=6),
    )


def _match(txn_id: str, status: str, docs=(CONTRACT, EVIDENCE), **kw) -> TxnMatch:
    return TxnMatch(txn_id=txn_id, ledger="AR", contract_no="K-1", documents=list(docs),
                    status=status, basis=kw.pop("basis", BASIS), **kw)


def _bundle(*ids: str) -> ContractBundle:
    return ContractBundle(
        contract_no="K-1", counterparty_names=["거래처"], contract_documents=[CONTRACT],
        evidence_documents=[EVIDENCE], transactions=[_txn(i) for i in ids],
        matches=[_match(i, "linked") for i in ids],
    )


def test_linked_requires_contract_and_evidence():
    _match("T1", "linked")
    with pytest.raises(ValidationError, match="linked"):
        _match("T1", "linked", docs=[CONTRACT])


def test_partial_needs_exactly_one_side():
    assert _match("T1", "partial", docs=[EVIDENCE]).has_evidence
    with pytest.raises(ValidationError, match="linked"):
        _match("T1", "partial")
    with pytest.raises(ValidationError, match="하나가 필요"):
        _match("T1", "partial", docs=[POLICY])


def test_missing_allows_only_policy_documents():
    m = _match("T1", "missing", docs=[POLICY], basis=[])
    assert m.needs_data_request
    with pytest.raises(ValidationError, match="missing"):
        _match("T1", "missing", docs=[CONTRACT], basis=[])


def test_conflict_requires_conflict_items_and_vice_versa():
    c = Conflict(field="contract_no", ledger_value="K-1", document_value="K-2", source="연결표 2행")
    assert _match("T1", "conflict", conflicts=[c]).needs_data_request
    with pytest.raises(ValidationError, match="상충 항목이 필요"):
        _match("T1", "conflict")
    with pytest.raises(ValidationError, match="conflict여야"):
        _match("T1", "linked", conflicts=[c])


def test_linked_requires_basis():
    with pytest.raises(ValidationError, match="매칭 근거"):
        _match("T1", "linked", basis=[])


def test_bundle_rejects_other_contract_and_data_request_txns():
    b = _bundle("T1", "T2")
    assert b.txn_ids == ["T1", "T2"] and b.total_amount == 200
    with pytest.raises(ValidationError, match="다른 계약"):
        ContractBundle(contract_no="K-2", counterparty_names=["거래처"], contract_documents=[CONTRACT],
                       transactions=[_txn("T1")], matches=[_match("T1", "linked")])
    with pytest.raises(ValidationError, match="자료요청"):
        ContractBundle(contract_no="K-1", counterparty_names=["거래처"], contract_documents=[CONTRACT],
                       transactions=[_txn("T1")], matches=[_match("T1", "missing", docs=[], basis=[])])


def test_bundle_document_roles_are_checked():
    with pytest.raises(ValidationError, match="계약서만"):
        ContractBundle(contract_no="K-1", counterparty_names=["거래처"], contract_documents=[EVIDENCE],
                       transactions=[_txn("T1")], matches=[_match("T1", "linked")])


def test_result_covers_every_transaction_once():
    missing = _match("T3", "missing", docs=[], basis=[])
    result = MatchingResult(bundles=[_bundle("T1", "T2")], data_requests=[missing],
                            common_documents=[POLICY], total_transactions=3)
    assert result.stats == {"연결됨": 2, "일부만": 0, "없음": 1, "상충": 0}

    with pytest.raises(ValidationError, match="원장 4건"):
        MatchingResult(bundles=[_bundle("T1", "T2")], data_requests=[missing], total_transactions=4)
    with pytest.raises(ValidationError, match="여러 곳"):
        MatchingResult(bundles=[_bundle("T1", "T2")], data_requests=[_match("T2", "missing", docs=[], basis=[])],
                       total_transactions=3)


def test_result_bucket_rules():
    with pytest.raises(ValidationError, match="data_requests"):
        MatchingResult(bundles=[], data_requests=[_match("T1", "linked")], total_transactions=1)
    with pytest.raises(ValidationError, match="unbundled"):
        MatchingResult(bundles=[], unbundled=[_match("T1", "partial", docs=[CONTRACT])], total_transactions=1)
    MatchingResult(bundles=[], unbundled=[_match("T1", "partial", docs=[EVIDENCE])], total_transactions=1)


@pytest.mark.parametrize("ledger,file", [("AR", "2026_매출원장.xlsx"), ("AP", "2026_비용원장.xlsx")])
def test_ledger_contract_no_column_is_read(ledger, file):
    sets = sorted(p for p in (PROJECT_ROOT / "data").glob("set_*/INPUT") if (p / file).is_file())
    if not sets:
        pytest.skip("Shared course inputs are not included in Git.")
    for path in sets:
        txns, info = load_ledger(path / file, ledger, load_yaml("columns.yaml"))
        assert "contract_no" in info.mapping, path
        assert all(t.contract_no for t in txns), path
