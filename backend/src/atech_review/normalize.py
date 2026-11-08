"""To-Be 1 (Code) — 자료 정규화.

매출원장·비용원장·재무요약 Excel을 실제로 읽어 공통 스키마로 변환하고,
원장과 재무요약을 대사한다. 헤더 위치·시트명은 고정하지 않고 내용으로 찾는다.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from .schema import (
    ColumnMapping,
    FinancialSummary,
    NormalizedData,
    ReconciliationCheck,
    SourceRef,
    Transaction,
)

# 열 매핑 제안 함수: (ledger, 헤더 목록, 샘플 행, 못 찾은 필드, 필드 설명, 이전 오류) -> {필드: 헤더}
ColumnMapper = Callable[[str, list[str], list[list[Any]], list[str], dict[str, str], str | None], dict[str, str]]


class NormalizationError(ValueError):
    pass


# ── 공통 유틸 ─────────────────────────────────────────────────────────
def _to_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise NormalizationError(f"날짜 형식을 해석할 수 없습니다: {value!r}")


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    return int(round(float(str(value).replace(",", "").strip())))


def _to_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _key(text: str) -> str:
    """열 이름 비교용: 공백·대소문자·괄호·구두점 무시."""
    return re.sub(r"[\s()\[\]._/-]", "", text).lower()


def _find_header_row(ws: Worksheet, marker: str, max_scan: int = 20) -> tuple[int, dict[str, int]]:
    """marker 텍스트가 있는 행을 헤더로 보고 (행 번호, {헤더: 열 번호})를 돌려준다."""
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, max_scan)):
        values = {_to_str(c.value): c.column for c in row if _to_str(c.value)}
        if marker in values:
            return row[0].row, values
    raise NormalizationError(f"[{ws.title}] '{marker}' 헤더 행을 찾지 못했습니다.")


# ── 원장: 헤더 찾기 · 열 매핑 ─────────────────────────────────────────
def _guess_header_row(ws: Worksheet, all_synonyms: set[str], max_scan: int = 20) -> int:
    """동의어와 가장 많이 겹치는 행, 없으면 텍스트 셀이 가장 많은 행을 헤더로 본다."""
    best, best_score = None, (-1, -1)
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, max_scan)):
        texts = [_to_str(c.value) for c in row if isinstance(c.value, str) and _to_str(c.value)]
        score = (sum(_key(t) in all_synonyms for t in texts), len(texts))
        if len(texts) >= 3 and score > best_score:
            best, best_score = row[0].row, score
    if best is None:
        raise NormalizationError(f"[{ws.title}] 헤더 행을 찾지 못했습니다.")
    return best


def _dictionary_mapping(headers: list[str], fields: list[str], cols_cfg: dict[str, Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field in fields:
        synonyms = {_key(s) for s in cols_cfg["fields"][field]["synonyms"]}
        for h in headers:
            if h not in used and _key(h) in synonyms:
                mapping[field] = h
                used.add(h)
                break
    return mapping


def validate_mapping(
    mapping: dict[str, str], headers: list[str], rows: list[list[Any]], col_index: dict[str, int], required: list[str]
) -> list[str]:
    """매핑이 실제 데이터로 해석되는지 Code가 검증한다."""
    errors: list[str] = []
    missing = [f for f in required if f not in mapping]
    if missing:
        errors.append(f"필수 필드가 매핑되지 않음: {missing}")
    bad = [h for h in mapping.values() if h not in headers]
    if bad:
        errors.append(f"존재하지 않는 열 이름: {bad}")
    dup = sorted({h for h in mapping.values() if list(mapping.values()).count(h) > 1})
    if dup:
        errors.append(f"한 열이 여러 필드에 매핑됨: {dup}")
    if errors:
        return errors

    def rate(field: str, parse: Callable[[Any], Any]) -> float:
        vals = [r[col_index[mapping[field]] - 1] for r in rows if r[col_index[mapping[field]] - 1] not in (None, "")]
        if not vals:
            return 0.0
        ok = 0
        for v in vals:
            try:
                parse(v)
                ok += 1
            except (ValueError, TypeError, NormalizationError):
                pass
        return ok / len(vals)

    for field, parse in (("date", _to_date), ("ship_date", _to_date), ("amount", _to_int),
                         ("quantity", _to_int), ("unit_price", _to_int)):
        if field in mapping and rate(field, parse) < 0.95:
            errors.append(f"'{mapping[field]}' 열을 {field}로 해석할 수 없음 (95% 미만)")
    if "txn_id" in mapping:
        ids = [r[col_index[mapping["txn_id"]] - 1] for r in rows if r[col_index[mapping["txn_id"]] - 1]]
        if len(ids) != len(set(ids)):
            errors.append(f"'{mapping['txn_id']}' 열 값이 중복되어 거래 ID로 쓸 수 없음")
    return errors


# ── 원장 ─────────────────────────────────────────────────────────────
def load_ledger(
    path: Path,
    ledger: str,
    cols_cfg: dict[str, Any],
    mapper: ColumnMapper | None = None,
    max_mapper_attempts: int = 2,
) -> tuple[list[Transaction], ColumnMapping]:
    wb = load_workbook(path, data_only=True, read_only=False)
    ws = wb.worksheets[0]
    spec = cols_cfg["ledgers"][ledger]
    fields = spec["required"] + spec["optional"]
    all_syn = {_key(s) for f in fields for s in cols_cfg["fields"][f]["synonyms"]}

    header_row = _guess_header_row(ws, all_syn)
    col_index = {_to_str(c.value): c.column for c in ws[header_row] if _to_str(c.value)}
    headers = list(col_index)
    rows = [list(r) for r in ws.iter_rows(min_row=header_row + 1, values_only=True) if any(v is not None for v in r)]

    # 1) 사전 매핑 (Code)
    mapping = _dictionary_mapping(headers, fields, cols_cfg)
    method = "dictionary"
    errors = validate_mapping(mapping, headers, rows, col_index, spec["required"])

    # 2) 사전으로 안 되면 AI가 매핑을 제안하고 Code가 검증
    if errors:
        if mapper is None:
            raise NormalizationError(f"[{path.name}] 열 매핑 실패: {errors}")
        missing = [f for f in fields if f not in mapping]
        descriptions = {f: cols_cfg["fields"][f]["description"] for f in fields}
        feedback = None
        for _ in range(max_mapper_attempts):
            proposal = mapper(ledger, headers, rows[:3], missing, descriptions, feedback)
            candidate = {**mapping, **{f: h for f, h in proposal.items() if f in fields and h}}
            errors = validate_mapping(candidate, headers, rows, col_index, spec["required"])
            if not errors:
                mapping, method = candidate, "ai"
                break
            feedback = "; ".join(errors)
        if errors:
            raise NormalizationError(f"[{path.name}] AI 열 매핑도 검증 실패: {errors}")

    col_of = {field: col_index[h] for field, h in mapping.items()}
    foreign = {_key(x) for x in cols_cfg["foreign_labels"]}
    txns: list[Transaction] = []
    for offset, row in enumerate(ws.iter_rows(min_row=header_row + 1)):
        raw = {field: row[col - 1].value for field, col in col_of.items()}
        if not _to_str(raw.get("txn_id")):
            continue  # 빈 행
        rec: dict[str, Any] = {
            "txn_id": _to_str(raw["txn_id"]),
            "ledger": ledger,
            "date": _to_date(raw["date"]),
            "counterparty_code": _to_str(raw["counterparty_code"]),
            "counterparty_name": _to_str(raw["counterparty_name"]),
            "amount": _to_int(raw["amount"]),
            "memo": _to_str(raw.get("memo")),
            "source": SourceRef(file=path.name, sheet=ws.title, row=header_row + 1 + offset),
        }
        if ledger == "AR":
            domestic_foreign = _to_str(raw.get("domestic_foreign"))
            rec.update(
                country=_to_str(raw.get("country")),
                is_foreign=None if domestic_foreign is None else _key(domestic_foreign) in foreign,
                item_code=_to_str(raw.get("item_code")),
                item_name=_to_str(raw.get("item_name")),
                quantity=_to_int(raw.get("quantity")),
                unit_price=_to_int(raw.get("unit_price")),
                ship_date=_to_date(raw.get("ship_date")),
            )
        else:
            rec.update(
                account_code=_to_str(raw.get("account_code")),
                account_name=_to_str(raw.get("account_name")),
                posting_class=_to_str(raw.get("posting_class")),
                quantity=_to_int(raw.get("quantity")),
                unit_price=_to_int(raw.get("unit_price")),
            )
        txns.append(Transaction(**rec))

    info = ColumnMapping(
        file=path.name,
        ledger=ledger,
        header_row=header_row,
        mapping=mapping,
        method=method,
        unmapped_headers=[h for h in headers if h not in mapping.values()],
    )
    return txns, info


# ── 재무요약 ──────────────────────────────────────────────────────────
_YEAR = re.compile(r"^(19|20)\d{2}$")


def _read_year_table(ws: Worksheet, marker: str) -> tuple[list[str], dict[str, dict[str, float]]]:
    header_row, header = _find_header_row(ws, marker)
    label_col = header[marker]
    year_cols = {name: col for name, col in header.items() if _YEAR.match(name)}
    table: dict[str, dict[str, float]] = {}
    for row in ws.iter_rows(min_row=header_row + 1):
        label = _to_str(row[label_col - 1].value)
        if not label:
            continue
        values: dict[str, float] = {}
        for year, col in year_cols.items():
            v = row[col - 1].value
            if isinstance(v, str) and v.startswith("="):
                raise NormalizationError(
                    f"[{ws.title}] {label}/{year} 수식의 계산값이 없습니다. Excel에서 저장 후 다시 실행하세요."
                )
            if isinstance(v, (int, float)):
                values[year] = float(v)
        if values:
            table[label] = values
    return sorted(year_cols), table


def load_financials(path: Path) -> FinancialSummary:
    wb = load_workbook(path, data_only=True)
    items: dict[str, dict[str, float]] = {}
    monthly: dict[str, dict[str, float]] = {}
    years: list[str] = []
    memo: str | None = None
    title = ""
    for ws in wb.worksheets:
        texts = {_to_str(c.value) for row in ws.iter_rows(max_row=20) for c in row}
        if "구분" in texts:  # 연도별 재무요약 표
            title = _to_str(ws.cell(1, 1).value) or ws.title
            years, items = _read_year_table(ws, "구분")
            header_row, header = _find_header_row(ws, "구분")
            memo_col = next((c for name, c in header.items() if "메모" in name), None)
            if memo_col:
                memo_values = [
                    _to_str(ws.cell(r, memo_col).value)
                    for r in range(header_row + 1, ws.max_row + 1)
                ]
                memo = " ".join(v for v in memo_values if v) or None
        elif "월" in texts:  # 월별 매출 표
            _, monthly = _read_year_table(ws, "월")
    if not items:
        raise NormalizationError(f"[{path.name}] 재무요약 표('구분' 헤더)를 찾지 못했습니다.")
    return FinancialSummary(
        title=title,
        years=years,
        items=items,
        monthly_sales=monthly,
        memo=memo,
        source_file=path.name,
    )


# ── 대사 ─────────────────────────────────────────────────────────────
def reconcile(
    sales: list[Transaction],
    expenses: list[Transaction],
    fin: FinancialSummary,
    fiscal_year: int,
) -> list[ReconciliationCheck]:
    checks: list[ReconciliationCheck] = []
    year = str(fiscal_year)

    def add(name: str, expected: float, actual: float, note: str | None = None) -> None:
        checks.append(
            ReconciliationCheck(
                name=name,
                expected=expected,
                actual=actual,
                difference=actual - expected,
                passed=abs(actual - expected) < 0.5,
                note=note,
            )
        )

    # 1) 매출원장 합계 = 재무요약 매출액
    if "매출액" in fin.items and year in fin.items["매출액"]:
        add("매출원장 합계 vs 재무요약 매출액", fin.items["매출액"][year], sum(t.amount for t in sales))

    # 2) 월별 매출 합계 = 월별매출 시트
    by_month: dict[int, int] = defaultdict(int)
    for t in sales:
        if t.date.year == fiscal_year:
            by_month[t.date.month] += t.amount
    for label, values in fin.monthly_sales.items():
        m = re.match(r"^(\d{1,2})월$", label)
        if m and year in values:
            add(f"{label} 매출 vs 월별매출", values[year], by_month.get(int(m.group(1)), 0))

    # 3) 전표번호 중복 없음 / 4) 회계연도 밖 거래 없음
    for name, txns in (("매출원장", sales), ("비용원장", expenses)):
        ids = [t.txn_id for t in txns]
        add(f"{name} 전표번호 중복 건수", 0, len(ids) - len(set(ids)))
        add(f"{name} 회계연도 외 거래 건수", 0, sum(t.date.year != fiscal_year for t in txns))
    return checks


# ── 진입점 ────────────────────────────────────────────────────────────
def normalize(
    data_dir: Path,
    files: dict[str, str],
    fiscal_year: int,
    cols_cfg: dict[str, Any],
    mapper: ColumnMapper | None = None,
) -> NormalizedData:
    sales, sales_map = load_ledger(data_dir / files["sales_ledger"], "AR", cols_cfg, mapper)
    expenses, exp_map = load_ledger(data_dir / files["expense_ledger"], "AP", cols_cfg, mapper)
    fin = load_financials(data_dir / files["financial_summary"])
    return NormalizedData(
        sales=sales,
        expenses=expenses,
        financials=fin,
        reconciliation=reconcile(sales, expenses, fin, fiscal_year),
        column_mappings=[sales_map, exp_map],
    )
