"""원장 정규화 (intake): 에이전트 계획은 가짜로 주고, Code의 실행·검증·재질문만 본다 (LLM 없음)."""

from datetime import date, datetime

import pytest
from openpyxl import Workbook

from atech_review.intake import IntakeError, parse_date, parse_number, run_intake

YEAR = 2026
SALES = [("S-1", datetime(2026, 1, 5), "C1", "가나상사", 1000), ("S-2", datetime(2026, 1, 20), "C2", "다라㈜", 2000),
         ("S-3", datetime(2026, 2, 3), "C1", "가나상사", 3000)]
EXPENSES = [("E-1", datetime(2026, 1, 9), "V1", "마바물류", "운반비", 400), ("E-2", datetime(2026, 3, 9), "V2", "사아", "소모품비", 600)]


def _book(tmp_path, sales_total=6000):
    """매출원장(머리에 제목·빈 행), 비용원장, 재무요약(연간·월별, 원장 사본 시트 포함)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Sales journal 2026"])
    ws.append([])
    ws.append(["Voucher", "Posting Date", "Customer Code", "Customer", "Net Amount"])
    for r in SALES:
        ws.append(list(r))
    wb.save(tmp_path / "ar.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "AP"
    ws.append(["전표", "일자", "거래처코드", "거래처명", "계정과목", "금액"])
    for r in EXPENSES:
        ws.append(list(r))
    wb.save(tmp_path / "ap.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "요약"
    ws.append(["구분", "2025", "2026"])
    ws.append(["매출액", 5000, sales_total])
    ws.append(["비용 합계", 900, 1000])
    ws2 = wb.create_sheet("월별")
    ws2.append(["월", "2026"])
    ws2.append(["1월", 3000])
    ws2.append(["2월", 3000])
    ws3 = wb.create_sheet("원장사본")
    ws3.append(["Voucher", "Posting Date", "Customer Code", "Customer", "Net Amount"])
    for r in SALES:
        ws3.append(list(r))
    wb.save(tmp_path / "summary.xlsx")
    return tmp_path


def _sales(header="Voucher", amount="Net Amount", header_row=3, **kw):
    cols = [("txn_id", header), ("date", "Posting Date"), ("counterparty_code", "Customer Code"),
            ("counterparty_name", "Customer"), ("amount", amount)]
    return {"file": "ar.xlsx", "sheet": "Sales", "role": "sales_ledger", "header_row": header_row,
            "columns": [{"field": f, "header": h} for f, h in cols], "amount_includes_vat": False,
            "date_order": None, "totals": [], **kw}


def _expense():
    cols = [("txn_id", "전표"), ("date", "일자"), ("counterparty_code", "거래처코드"), ("counterparty_name", "거래처명"),
            ("account_name", "계정과목"), ("amount", "금액")]
    return {"file": "ap.xlsx", "sheet": "AP", "role": "expense_ledger", "header_row": 1,
            "columns": [{"field": f, "header": h} for f, h in cols], "amount_includes_vat": False,
            "date_order": None, "totals": []}


def _other(sheet, role="unused", totals=()):
    return {"file": "summary.xlsx", "sheet": sheet, "role": role, "header_row": None, "columns": [],
            "amount_includes_vat": None, "date_order": None, "totals": list(totals)}


def _summary_sheets(copy_role="unused"):
    copy = _other("원장사본", copy_role)
    if copy_role == "sales_ledger":
        copy = {**_sales(header_row=1), "file": "summary.xlsx", "sheet": "원장사본"}
    return [_other("요약", "reconciliation", [{"ledger": "sales", "period": "year", "row_label": "매출액"},
                                              {"ledger": "expense", "period": "year", "row_label": "비용 합계"}]),
            _other("월별", "reconciliation", [{"ledger": "sales", "period": "2026-01", "row_label": "1월"},
                                              {"ledger": "sales", "period": "2026-02", "row_label": "2월"}]),
            copy]


def _good():
    return {"sheets": [_sales(), _expense(), *_summary_sheets()]}


class FakeAsk:
    def __init__(self, *plans):
        self.plans, self.prompts = list(plans), []

    def __call__(self, instructions, prompt, schema, name):
        self.prompts.append(prompt)
        return self.plans.pop(0), 0.001


def test_plan_reads_ledgers_and_reconciles(tmp_path):
    ask = FakeAsk(_good())
    r = run_intake(_book(tmp_path), YEAR, ask, cache_dir=None)
    assert len(r.txns) == 5 and r.asked == 1
    assert {t.ledger for t in r.txns} == {"AR", "AP"}
    assert all(c.passed for c in r.reconciliation) and len(r.reconciliation) == 4
    assert r.issues == []
    t = next(t for t in r.txns if t.txn_id == "S-1")
    assert (t.date, t.amount, t.source.sheet, t.source.row) == (date(2026, 1, 5), 1000, "Sales", 4)
    assert "[시트 미리보기]" in ask.prompts[0] and "원장사본" in ask.prompts[0]


def test_cache_skips_agent(tmp_path):
    (tmp_path / "in").mkdir()
    data = _book(tmp_path / "in")
    run_intake(data, YEAR, FakeAsk(_good()), cache_dir=tmp_path / "cache")
    again = FakeAsk()
    r = run_intake(data, YEAR, again, cache_dir=tmp_path / "cache")
    assert r.asked == 0 and len(r.txns) == 5


def test_copy_sheet_read_as_ledger_is_rejected_and_reasked(tmp_path):
    bad = {"sheets": [_sales(), _expense(), *_summary_sheets(copy_role="sales_ledger")]}
    ask = FakeAsk(bad, _good())
    r = run_intake(_book(tmp_path), YEAR, ask, cache_dir=None)
    assert r.asked == 2 and len(r.txns) == 5
    assert "두 번 이상" in ask.prompts[1]


def test_wrong_column_caught_by_reconciliation_then_fixed(tmp_path):
    wrong = {"sheets": [_sales(amount="Customer Code"), _expense(), *_summary_sheets()]}  # 숫자로 안 읽히는 열
    ask = FakeAsk(wrong, _good())
    r = run_intake(_book(tmp_path), YEAR, ask, cache_dir=None)
    assert r.asked == 2 and r.issues == []
    assert "amount" in ask.prompts[1]


def test_unreadable_after_retry_stops(tmp_path):
    wrong = {"sheets": [_sales(header="없는 열"), _expense()]}
    with pytest.raises(IntakeError, match="없는 열"):
        run_intake(_book(tmp_path), YEAR, FakeAsk(wrong, wrong), cache_dir=None)


def test_ledger_defect_goes_to_human_not_stop(tmp_path):
    """원장 합계가 재무요약과 다르면 (데이터 하자) 멈추지 않고 사람 검토로."""
    ask = FakeAsk(_good(), _good())
    r = run_intake(_book(tmp_path, sales_total=9999), YEAR, ask, cache_dir=None)
    assert len(r.txns) == 5 and r.asked == 2
    assert any("대사 불일치" in i and "매출원장 연간" in i for i in r.issues)


def test_missing_label_is_reported(tmp_path):
    plan = _good()
    plan["sheets"][2]["totals"][0]["row_label"] = "총매출"
    r = run_intake(_book(tmp_path), YEAR, FakeAsk(plan, plan), cache_dir=None)
    assert any("대사 불가" in i and "찾지 못함" in i for i in r.issues)


def test_vat_included_amounts_converted(tmp_path):
    data = _book(tmp_path)
    plan = _good()
    plan["sheets"][1]["amount_includes_vat"] = True
    plan["sheets"][2]["totals"] = plan["sheets"][2]["totals"][:1]
    r = run_intake(data, YEAR, FakeAsk(plan), cache_dir=None)
    assert next(t for t in r.txns if t.txn_id == "E-1").amount == 364  # 400 / 1.1
    assert any("부가세 포함" in n for n in r.notes)


def test_csv_ledger_with_text_values(tmp_path):
    (tmp_path / "ar.csv").write_text(
        "전표번호,거래일,고객코드,고객명,금액\nS-1,05/03/2026,C1,가나,\"1,000원\"\nS-2,07/03/2026,C2,다라,(500)\n,,,합계,500\n",
        encoding="utf-8-sig")
    cols = [("txn_id", "전표번호"), ("date", "거래일"), ("counterparty_code", "고객코드"),
            ("counterparty_name", "고객명"), ("amount", "금액")]
    plan = {"sheets": [{"file": "ar.csv", "sheet": "", "role": "sales_ledger", "header_row": 1,
                        "columns": [{"field": f, "header": h} for f, h in cols], "amount_includes_vat": False,
                        "date_order": "dmy", "totals": []}]}
    r = run_intake(tmp_path, YEAR, FakeAsk(plan), cache_dir=None)
    assert [(t.date, t.amount) for t in r.txns] == [(date(2026, 3, 5), 1000), (date(2026, 3, 7), -500)]
    assert any("합계 행" in n for n in r.notes)


def test_empty_required_value_reported(tmp_path):
    data = _book(tmp_path)
    from openpyxl import load_workbook
    wb = load_workbook(data / "ap.xlsx")
    wb.active["D2"] = None  # E-1 거래처명 비움
    wb.save(data / "ap.xlsx")
    r = run_intake(data, YEAR, FakeAsk(_good(), _good()), cache_dir=None)
    assert any("값이 빈 거래 행 1개" in i for i in r.issues)
    assert "E-1" not in {t.txn_id for t in r.txns}


def test_parse_values():
    assert parse_date("2026년 3월 5일") == date(2026, 3, 5)
    assert parse_date("2026-03-05 00:00:00") == date(2026, 3, 5)
    assert parse_date("05/03/2026", "dmy") == date(2026, 3, 5)
    with pytest.raises(ValueError, match="모호"):
        parse_date("05/03/2026")
    assert parse_date("25/03/2026") == date(2026, 3, 25)  # 순서가 하나로만 해석됨
    assert parse_number("₩ 1,200") == 1200 and parse_number("(300)") == -300 and parse_number("-") is None
    with pytest.raises(ValueError):
        parse_number("가나")
