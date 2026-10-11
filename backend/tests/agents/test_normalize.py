"""To-Be 1: Excel 정규화·열 매핑·대사."""

import pytest
from openpyxl import load_workbook

from atech_review.normalize import NormalizationError, load_ledger


def test_ledger_counts(data):
    assert len(data.sales) == 100
    assert len(data.expenses) == 50


def test_reconciliation_all_pass(data):
    assert [c.name for c in data.reconciliation if not c.passed] == []


def test_dictionary_mapping_used_for_original(data):
    assert {m.method for m in data.column_mappings} == {"dictionary"}


def test_source_row_points_to_same_txn(data, raw_dir):
    t = data.sales[0]
    ws = load_workbook(raw_dir / t.source.file, read_only=True).worksheets[0]
    row = next(ws.iter_rows(min_row=t.source.row, max_row=t.source.row, values_only=True))
    assert row[0] == t.txn_id


def _variant(tmp_path, raw_dir, mutate):
    wb = load_workbook(raw_dir / "2026_매출원장.xlsx")
    mutate(wb.worksheets[0])
    path = tmp_path / "variant.xlsx"
    wb.save(path)
    return path


def test_header_row_found_by_content(tmp_path, raw_dir, cols_cfg):
    path = _variant(tmp_path, raw_dir, lambda ws: ws.insert_rows(1, amount=2))
    txns, info = load_ledger(path, "AR", cols_cfg)
    assert len(txns) == 100 and info.header_row == 5
    assert txns[0].source.row == 6


def test_synonym_header_mapped_by_dictionary(tmp_path, raw_dir, cols_cfg):
    path = _variant(tmp_path, raw_dir, lambda ws: setattr(ws.cell(3, 4), "value", "거래처명"))
    txns, info = load_ledger(path, "AR", cols_cfg)
    assert info.method == "dictionary" and info.mapping["counterparty_name"] == "거래처명"
    assert txns[0].counterparty_name


def test_unknown_header_uses_mapper_and_is_validated(tmp_path, raw_dir, cols_cfg):
    path = _variant(tmp_path, raw_dir, lambda ws: setattr(ws.cell(3, 4), "value", "매출처 상호"))
    calls = []

    def mapper(ledger, headers, samples, missing, descriptions, feedback):
        calls.append(missing)
        return {"counterparty_name": "매출처 상호"}

    txns, info = load_ledger(path, "AR", cols_cfg, mapper=mapper)
    assert info.method == "ai" and calls and "counterparty_name" in calls[0]
    assert len(txns) == 100


def test_wrong_ai_mapping_is_rejected(tmp_path, raw_dir, cols_cfg):
    path = _variant(tmp_path, raw_dir, lambda ws: setattr(ws.cell(3, 2), "value", "처리일"))  # 거래일 열

    def bad_mapper(*_):
        return {"date": "품목명"}  # 날짜가 아닌 열

    with pytest.raises(NormalizationError):
        load_ledger(path, "AR", cols_cfg, mapper=bad_mapper)


def test_missing_mapping_without_mapper_fails(tmp_path, raw_dir, cols_cfg):
    path = _variant(tmp_path, raw_dir, lambda ws: setattr(ws.cell(3, 4), "value", "매출처 상호"))
    with pytest.raises(NormalizationError):
        load_ledger(path, "AR", cols_cfg)


def test_financials_loaded(data):
    fin = data.financials
    assert "매출액" in fin.items and "영업이익" in fin.items
    assert len(fin.monthly_sales) == 12
    assert fin.memo
