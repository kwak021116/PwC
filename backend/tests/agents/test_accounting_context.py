"""기장 상태의 범위 연결. 가상의 이름·금액만 쓰며 LLM·외부 API는 호출하지 않는다."""

from datetime import date

import pytest

from atech_review.contract_review.agent import Session, bundle_prompt
from atech_review.contract_review.unit import build_units
from atech_review.matching.assemble import assemble
from atech_review.matching.context import attach_accounting_contexts
from atech_review.matching.documents import verify_facts
from atech_review.matching.link import Ambiguous, link_by_code
from atech_review.matching.resolve import check_choice, verifiable
from atech_review.matching_schema import DocumentFacts, DocumentLine
from atech_review.schema import SourceRef, Transaction


def txn(i, contract="K-A", year=2031, party="해당거래처", amount=170):
    return Transaction(txn_id=i, ledger="AR", date=date(year, 6, 1), counterparty_code="P", counterparty_name=party,
                       amount=amount, contract_no=contract, source=SourceRef(file="l.xlsx", sheet="s", row=6))


def state(party="해당거래처", amount=0, year=2031, **kw):
    return DocumentLine(kind="accounting_state", counterparty=party, amount=amount, scope_year=year,
                        scope_quote=f"{party} {year}년 관련계정 기장 {amount}원", **kw)


def make_result(rows, lines):
    facts = {f"{k}.pdf": DocumentFacts(file_name=f"{k}.pdf", kind="contract", document_no=k,
                                     counterparties=list({t.counterparty_name for t in rows if t.contract_no == k}))
             for k in {t.contract_no for t in rows}}
    facts["statement.pdf"] = DocumentFacts(file_name="statement.pdf", kind="summary", lines=lines)
    code = link_by_code(rows, facts)
    return assemble(rows, code.links, facts), facts, code


@pytest.mark.parametrize("amount", [0, 75, -25, None])
def test_state_amount_is_not_compared_to_sales_and_does_not_prove_performance(amount):
    rows = [txn("X1"), txn("X2")]
    result, facts, code = make_result(rows, [state(amount=amount)])
    assert not code.ambiguous
    assert not attach_accounting_contexts(result, facts)
    bundle = result.bundles[0]
    assert bundle.accounting_contexts[0].txn_ids == ["X1", "X2"]
    assert bundle.accounting_contexts[0].line.amount == amount
    assert all(m.status == "partial" and not m.has_evidence for m in bundle.matches)
    assert not result.unlinked_documents
    # 2번은 파일 전체와 적용 행·범위를 모두 받는다. 0원 거래를 새로 만들지 않는다.
    unit = build_units(rows, result)[0]
    assert unit.accounting_contexts and "statement.pdf" in unit.evidence_files
    assert len(unit.txns) == 2
    session = Session(unit=unit, ledger=rows, closing=date(2031, 12, 31),
                      pages={"K-A.pdf": {1: "계약 원문"}, "statement.pdf": {1: "기장 확인 원문"}})
    prompt = bundle_prompt(session, [], False, [], 1000)
    assert "발생·이행의 증명이 아님" in prompt and "scope_quote" in prompt


def test_multiple_parties_and_years_do_not_share_accounting_state():
    rows = [txn("A"), txn("B", "K-B", party="다른거래처"), txn("C", "K-C", year=2030)]
    result, facts, _ = make_result(rows, [state(), state(party="다른거래처", amount=25)])
    assert not attach_accounting_contexts(result, facts)
    by = {b.contract_no: b for b in result.bundles}
    assert by["K-A"].accounting_contexts[0].txn_ids == ["A"]
    assert by["K-B"].accounting_contexts[0].txn_ids == ["B"]
    assert not by["K-C"].accounting_contexts


def test_two_contracts_same_party_require_explicit_scope_not_guessing():
    rows = [txn("A"), txn("B", "K-B")]
    result, facts, _ = make_result(rows, [state()])
    pending = attach_accounting_contexts(result, facts)
    assert len(pending) == 1 and "복수 계약" in pending[0]["reason"]
    assert all(not b.accounting_contexts for b in result.bundles)


def test_explicit_contract_disambiguates_and_no_match_remains_visible():
    rows = [txn("A"), txn("B", "K-B")]
    result, facts, _ = make_result(rows, [state(contract_no="K-B"), state(party="없는거래처")])
    pending = attach_accounting_contexts(result, facts)
    assert len(pending) == 1 and pending[0]["line"]["counterparty"] == "없는거래처"
    by = {b.contract_no: b for b in result.bundles}
    assert not by["K-A"].accounting_contexts
    assert by["K-B"].accounting_contexts[0].txn_ids == ["B"]


@pytest.mark.parametrize("line", [state(year=None), state(scope_error="원문 확인 실패"),
                                   state(period_from=date(2031, 1, 1)),
                                   state(period_from=date(2031, 12, 1), period_to=date(2031, 1, 1))])
def test_unverifiable_or_incomplete_scope_is_not_silenced(line):
    result, facts, _ = make_result([txn("A")], [line])
    assert len(attach_accounting_contexts(result, facts)) == 1
    assert not result.bundles[0].accounting_contexts


def test_real_zero_transaction_is_matched_and_verified_as_zero():
    t = txn("Z", amount=0)
    d = DocumentFacts(file_name="zero.pdf", kind="evidence", counterparties=[t.counterparty_name],
                      lines=[DocumentLine(kind="transaction", counterparty=t.counterparty_name,
                                          amount=0, date=t.date)])
    code = link_by_code([t], {d.file_name: d})
    assert [link.txn_id for link in code.links] == ["Z"] and not code.ambiguous
    assert verifiable(d.lines[0], [t], [t])
    assert check_choice(Ambiguous(d.file_name, d.lines[0], ""), ["Z"], {"Z"}, {"Z": t}) is None


def test_actual_missing_transaction_stays_unresolved_next_to_state():
    result, facts, code = make_result([txn("A")], [state(), DocumentLine(
        kind="transaction", counterparty="해당거래처", amount=999, date=date(2031, 12, 1))])
    assert len(code.ambiguous) == 1 and code.ambiguous[0].line.amount == 999
    assert not attach_accounting_contexts(result, facts)
    assert result.bundles[0].accounting_contexts


def test_source_scope_must_belong_to_its_own_quote_not_another_row():
    text = "해당거래처 2031년 기장 0원\n다른거래처 2030년 계약 K-B 기장 75원"
    raw = {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
           amount=0, scope_year=2030, contract_no="K-B", scope_quote="해당거래처 2031년 기장 0원")]}
    doc = verify_facts(raw, text, "s.pdf", [])
    assert "적용 연도" in doc.lines[0].scope_error and "적용 계약번호" in doc.lines[0].scope_error


def test_bad_state_amount_is_retained_for_review_not_dropped():
    raw = {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
           amount=999, scope_year=2031, scope_quote="해당거래처 2031년 기장 0원")]}
    doc = verify_facts(raw, "해당거래처 2031년 기장 0원", "s.pdf", [])
    assert len(doc.lines) == 1 and doc.lines[0].amount is None and doc.lines[0].scope_error


def test_context_only_document_flows_through_matching_without_transaction_search(monkeypatch, tmp_path):
    from atech_review.matching import run as module
    rows = [txn("A"), txn("B", "K-B", party="다른거래처")]
    _, facts, _ = make_result(rows, [state(), state(party="다른거래처", amount=40)])
    monkeypatch.setattr(module, "interpret_documents", lambda *a, **kw: (facts, {}, 0.0))
    calls = []

    def ask(*args):
        calls.append(args)
        raise AssertionError("확정된 기장 범위를 거래 검색으로 보내면 안 됨")

    result, report = module.run_matching(rows, tmp_path, ask=ask, cache_dir=None)
    assert not calls and not report.unresolved and report.accounting_contexts == 2
    assert all(b.accounting_contexts for b in result.bundles)
    assert all(not m.has_evidence for b in result.bundles for m in b.matches)


def test_scope_period_selects_only_covered_transactions():
    rows = [txn("A"), txn("B").model_copy(update={"date": date(2031, 12, 1)})]
    result, facts, _ = make_result(rows, [state(period_from=date(2031, 1, 1), period_to=date(2031, 6, 30))])
    assert not attach_accounting_contexts(result, facts)
    assert result.bundles[0].accounting_contexts[0].txn_ids == ["A"]
