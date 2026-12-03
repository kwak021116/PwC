"""공통 머리글과 행의 근거를 분리한다. 실제 데이터셋의 이름·금액은 사용하지 않는다."""
from datetime import date

import pytest
from test_accounting_context import make_result, txn

from atech_review.config import load_yaml
from atech_review.matching.context import attach_accounting_contexts
from atech_review.matching.documents import has_month, has_number, interpret_document, verify_facts
from atech_review.matching.link import _match_line
from atech_review.matching_schema import DocumentLine


def test_numeric_cells_never_merge_across_lines():
    text = "자산0\n12,000,000\n충당금0\n35,000,000"
    assert has_number(text, 0) and has_number(text, 12_000_000) and has_number(text, 35_000_000)
    assert not has_number(text, 1235_000_000)
    assert has_number("1 234 567원", 1_234_567)
    assert not has_number("12\n345", 12345)


def test_month_range_allows_omitted_first_unit():
    assert has_month("2031년 2~8월", date(2031, 2, 1))
    assert has_month("2031년 2~8월", date(2031, 8, 1))
    assert not has_month("2031년 2~8월", date(2031, 1, 1))


def test_verified_common_header_can_supply_party_contract_and_year():
    header = "거래처 해당거래처\n관련 계약 K-A\n확인 범위 2031년 결산"
    row = "기장 충당금\n0원"
    raw = {"kind": "summary", "counterparties": ["해당거래처"], "contract_nos": ["K-A"],
           "lines": [dict(kind="accounting_state", counterparty="해당거래처", contract_no="K-A",
                          scope_year=2031, amount=0, scope_quote=row, scope_context=[header])]}
    doc = verify_facts(raw, f"{header}\n{row}", "statement.pdf", [], ["해당거래처"])
    assert doc.lines[0].scope_error is None
    result, facts, _ = make_result([txn("X")], doc.lines)
    assert not attach_accounting_contexts(result, facts)
    assert result.bundles[0].accounting_contexts[0].line.scope_context == [header]


@pytest.mark.parametrize("header,year", [("2034-12-31 마감 기준",2034), ("as of 2038/06/30",2038),
                                       ("2034년 및 2035년 결산",None), ("작성일 2034-12-31",None)])
def test_missing_year_uses_only_unambiguous_verified_closing_header(header, year):
    row = "거래처Z / 기장 충당금 / 0원"
    raw = {"kind":"summary", "counterparties":["거래처Z"], "lines":[dict(kind="accounting_state",
           counterparty="거래처Z", scope_year=None, amount=0, scope_quote=row, scope_context=[header])]}
    line = verify_facts(raw, f"{header}\n{row}", "source.pdf", []).lines[0]
    assert line.scope_year == year
    if year is None:
        assert line.scope_error


def test_other_party_row_cannot_be_inherited_as_a_header():
    first = "거래처A 2031년 기장 7원"
    second = "거래처B 2030년 기장 0원"
    raw = {"kind": "summary", "counterparties": ["거래처A", "거래처B"], "lines": [
        dict(kind="accounting_state", counterparty="거래처A", scope_year=2031, amount=7, scope_quote=first),
        dict(kind="accounting_state", counterparty="거래처A", scope_year=2031, amount=0,
             scope_quote=second, scope_context=[first])]}
    doc = verify_facts(raw, f"{first}\n{second}", "s.pdf", [], ["거래처A", "거래처B"])
    assert doc.lines[0].scope_error is None
    assert doc.lines[1].scope_error and "충돌" in doc.lines[1].scope_error


def test_rewritten_quote_does_not_pass_even_when_all_words_exist():
    row = "해당거래처\n기장 충당금\n0원"
    raw = {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
           amount=0, scope_year=2031, scope_quote="해당거래처 - 기장 충당금 - 0원")]}
    assert verify_facts(raw, f"2031년\n{row}", "s.pdf", []).lines[0].scope_error


@pytest.mark.parametrize("month", [2, 5, 9])
def test_repeated_amount_is_matched_by_provided_month_not_invoice_date(month):
    header = "대상 해당거래처\n관련 계약 K-A\n2031년 서비스"
    row = f"{month}월\n당월 이행 완료\n170원"
    import calendar
    raw = {"kind": "evidence", "contract_nos": ["K-A"], "counterparties": ["해당거래처"], "lines": [
        dict(kind="transaction", counterparty="해당거래처", amount=170,
             period_from=f"2031-{month:02d}-01", period_to=f"2031-{month:02d}-{calendar.monthrange(2031, month)[1]}",
             scope_quote=row, scope_context=[header])]}
    line = verify_facts(raw, f"{header}\n{row}", "s.pdf", []).lines[0]
    assert line.is_period and not line.scope_error
    txns = [txn(str(m)).model_copy(update={"date": date(2031, m, 10)}) for m in [2, 5, 9]]
    hit, _ = _match_line(line, txns)
    assert [t.txn_id for t in hit] == [str(month)]


def test_invalid_scope_does_not_become_a_transaction_match():
    line = DocumentLine(kind="transaction", amount=170, scope_error="원문 검증 실패")
    assert _match_line(line, [txn("X")])[0] is None


def test_failed_quote_gets_one_grounded_retry(monkeypatch, tmp_path):
    from atech_review.document_reader import DocumentPage, DocumentRecord
    from atech_review.matching import documents
    row = "해당거래처 2031년 기장 충당금 0원"
    record = DocumentRecord(file_name="s.pdf", pages=[DocumentPage(page=1, text=row)])
    monkeypatch.setattr(documents, "read_pdf", lambda _: record)
    calls = []

    def ask(*args):
        calls.append(args)
        return {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
                scope_year=2031, amount=0, scope_quote=row if len(calls)>1 else "틀린 인용")]}, 0.001

    cfg = load_yaml("matching.yaml")
    facts, _, usd = interpret_document(tmp_path / "s.pdf", [], cfg, ask, cache_dir=None)
    assert len(calls) == 2 and "검증 실패" in calls[1][1]
    assert not facts.lines[0].scope_error and usd == pytest.approx(0.002)


def test_retry_cannot_silently_delete_unresolved_booking_state(monkeypatch, tmp_path):
    from atech_review.document_reader import DocumentPage, DocumentRecord
    from atech_review.matching import documents
    record = DocumentRecord(file_name="s.pdf", pages=[DocumentPage(page=1, text="기장 상태 0원")])
    monkeypatch.setattr(documents, "read_pdf", lambda _: record)
    calls = []

    def ask(*args):
        calls.append(args)
        return {"kind": "summary", "lines": [] if len(calls)>1 else [dict(
            kind="accounting_state", amount=0, scope_quote="원문에 없는 인용")]}, 0.0

    facts, _, _ = interpret_document(tmp_path / "s.pdf", [], load_yaml("matching.yaml"), ask, cache_dir=None)
    assert len(calls) == 2 and len(facts.lines) == 1 and facts.lines[0].scope_error


def test_missing_scope_is_a_validation_failure_even_when_quote_is_exact():
    header = "확인 범위 2031년"
    row = "해당거래처 기장 충당금 0원"
    raw = {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
           amount=0, scope_quote=row, scope_context=[header])]}
    assert verify_facts(raw, f"{header}\n{row}", "s.pdf", []).lines[0].scope_error


def test_unbooked_month_state_can_belong_to_contract_without_fabricating_a_transaction():
    from test_accounting_context import state
    line = state(period_from=date(2031, 12, 1), period_to=date(2031, 12, 31))
    result, facts, _ = make_result([txn("EARLIER")], [line])
    assert not attach_accounting_contexts(result, facts)
    context = result.bundles[0].accounting_contexts[0]
    assert context.txn_ids == [] and context.line.period_from.month == 12
    assert result.bundles[0].txn_ids == ["EARLIER"]


def test_wrong_year_is_not_attached_as_an_unbooked_month():
    from test_accounting_context import state
    line = state(year=2032, period_from=date(2032, 12, 1), period_to=date(2032, 12, 31))
    result, facts, _ = make_result([txn("EARLIER")], [line])
    assert attach_accounting_contexts(result, facts)
    assert not result.bundles[0].accounting_contexts


def test_single_subject_form_can_put_applicability_after_its_amount():
    row = "월 사용료 170원"
    header = "거래처 해당거래처\n계약 K-A"
    applicability = "적용기간 2031-02-01~2032-01-31"
    raw = {"kind": "evidence", "counterparties": ["해당거래처"], "contract_nos": ["K-A"],
           "lines": [dict(kind="transaction", counterparty="해당거래처", contract_no="K-A", amount=170,
                          scope_quote=row, scope_context=[header, applicability])]}
    doc = verify_facts(raw, f"{header}\n{row}\n{applicability}", "s.pdf", [])
    assert not doc.lines[0].scope_error


def test_transaction_with_a_verified_voucher_id_is_not_extracted_twice():
    row = "T-77 해당거래처 공급가액 170원"
    raw = {"kind": "evidence", "lines": [dict(kind="transaction", amount=170, scope_quote=row)]}
    doc = verify_facts(raw, row, "s.pdf", ["T-77"])
    assert doc.txn_ids == ["T-77"] and not doc.lines


def test_document_cache_is_written_once_and_not_rewritten_on_read(monkeypatch, tmp_path):
    """캐시는 새로 추출했을 때만 임시 파일을 거쳐 쓴다. 캐시에서 읽은 실행은 파일을 다시 쓰지 않는다
    (같은 문서를 동시에 읽는 다른 실행이 쓰다 만 파일을 읽지 않게)."""
    from atech_review.document_reader import DocumentPage, DocumentRecord
    from atech_review.matching import documents
    row = "해당거래처 2031년 기장 충당금 0원"
    monkeypatch.setattr(documents, "read_pdf", lambda _: DocumentRecord(
        file_name="s.pdf", pages=[DocumentPage(page=1, text=row)]))
    (tmp_path / "s.pdf").write_bytes(b"pdf")
    calls = []

    def ask(*args):
        calls.append(args)
        return {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty="해당거래처",
                scope_year=2031, amount=0, scope_quote=row)]}, 0.001

    cfg, cache = load_yaml("matching.yaml"), tmp_path / "cache"
    interpret_document(tmp_path / "s.pdf", [], cfg, ask, cache_dir=cache)
    (written,) = list(cache.iterdir())
    stamp = written.stat().st_mtime_ns
    _, _, usd = interpret_document(tmp_path / "s.pdf", [], cfg, ask, cache_dir=cache)
    assert len(calls) == 1 and usd == 0 and written.stat().st_mtime_ns == stamp
    assert [p.name for p in cache.iterdir()] == [written.name]  # 임시 파일이 남지 않는다


def test_state_row_without_party_inherits_the_row_just_above_when_they_share_a_subject():
    """마감확인 표에서 거래처 없는 기장 상태 행("본사 UPS 증설 …")은 바로 위 거래처 행("새롬전력 / 본사 UPS")과 같은 대상을
    가리킬 때만 그 거래처를 이어받는다. 대상 단어가 겹치지 않으면 이어받지 않는다."""
    text = ("2026-12-31 마감 시점 전표 검색 결과\n상대방 / 관련 내용\n새롬전력 / 본사 UPS\n수선비 / 미지급금\n96,000,000\n"
            "본사 UPS 증설 / 당기 추가기록\n유형자산·감가상각비 반영\n0\n다른건 / 기타 정리\n잡비 반영\n0")
    def raw(quote):
        return {"kind": "summary", "lines": [dict(kind="accounting_state", counterparty=None, amount=0, scope_year=2026,
                                                   scope_quote=quote, scope_context=["2026-12-31 마감 시점 전표 검색 결과"])]}
    facts = verify_facts(raw("본사 UPS 증설 / 당기 추가기록\n유형자산·감가상각비 반영\n0"), text, "gl.pdf", [],
                         party_names=["새롬전력", "다온"])
    assert facts.lines[0].counterparty == "새롬전력" and not facts.lines[0].scope_error
    other = verify_facts(raw("다른건 / 기타 정리\n잡비 반영\n0"), text, "gl.pdf", [], party_names=["새롬전력", "다온"])
    assert other.lines[0].counterparty is None and "대상 계약·거래처 근거 필요" in other.lines[0].scope_error


def test_amendment_number_counts_as_the_same_contract_for_state_rows():
    """머리글의 "C-1 및 C-1-R"(원계약 + 부속 약정)은 계약 하나다. 계약번호 없는 기장 상태 행은 그 원계약 번호를 이어받고,
    행 인용에 없는 금액("수취액 전액"이 가리키는 다른 행의 금액)은 행을 미해결로 두지 않고 금액만 버린다."""
    text = ("확인서\n거래처·적용 대상\n한울\n관련 약정\nC-1 및 C-1-R\n최초 수취\n2026-12-01 공급가액180,000,000원 수취\n"
            "기장\n수취액 전액 매출, 매출원가108,000,000원")
    quote = "기장\n수취액 전액 매출, 매출원가108,000,000원"
    def raw(amount, nos):
        return {"kind": "summary", "contract_nos": nos, "lines": [dict(
            kind="accounting_state", counterparty="한울", amount=amount, scope_quote=quote,
            scope_context=["거래처·적용 대상\n한울", "관련 약정\nC-1 및 C-1-R"])]}
    (line,) = verify_facts(raw(108_000_000, ["C-1", "C-1-R"]), text, "x.pdf", [], ["한울"]).lines
    assert line.contract_no == "C-1" and line.amount == 108_000_000 and not line.scope_error
    facts = verify_facts(raw(180_000_000, ["C-1", "C-1-R"]), text, "x.pdf", [], ["한울"])
    assert facts.lines[0].amount is None and not facts.lines[0].scope_error
    assert any("금액 제외" in w for w in facts.warnings)


def test_two_different_contracts_in_header_are_not_inherited():
    text = "확인서\n거래처·적용 대상\n한울\n관련 약정\nC-1 및 C-2\n기장\n매출원가108,000,000원"
    raw = {"kind": "summary", "contract_nos": ["C-1", "C-2"], "lines": [dict(
        kind="accounting_state", counterparty="한울", amount=108_000_000, scope_quote="기장\n매출원가108,000,000원",
        scope_context=["거래처·적용 대상\n한울", "관련 약정\nC-1 및 C-2"])]}
    (line,) = verify_facts(raw, text, "x.pdf", [], ["한울"]).lines
    assert line.contract_no is None and "적용 연도·기간 또는 계약번호" in line.scope_error

