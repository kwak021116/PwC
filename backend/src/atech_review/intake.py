"""원장 정규화: 에이전트가 정형 파일(엑셀·CSV) 시트마다 역할과 읽기 계획을 정하고, Code가 계획대로 읽어 검증한다.

    ① 역할·계획 (에이전트, 호출 1번) → ② 실행 (Code) → ③ 검증 (Code) → 실패하면 이유를 붙여 다시 물음 (1회)

파일 이름·위치·시트 순서는 정해 두지 않는다. 계획이 맞는지는 결과로 확인한다:
필수 열·값 해석률·전표번호 중복, 그리고 원장 합계가 대사 기준 시트의 합계 행과 같은지.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from openpyxl import load_workbook
from pydantic import BaseModel, Field

from llm_runtime import ask_json, load_llm_settings

from .config import PROJECT_ROOT, load_yaml
from .schema import SourceRef, Transaction

CACHE_DIR = PROJECT_ROOT / "cache" / "intake"
Ask = Callable[..., tuple[dict[str, Any], float]]

Role = Literal["sales_ledger", "expense_ledger", "reconciliation", "unused"]
LEDGER_OF = {"sales_ledger": "AR", "expense_ledger": "AP"}
KIND_OF = {"sales_ledger": "sales", "expense_ledger": "expense"}
LABEL = {"sales": "매출원장", "expense": "비용원장"}
SUFFIXES = {".xlsx", ".xlsm", ".csv"}
_NUMERIC = {"amount", "quantity", "unit_price"}
_DATES = {"date", "ship_date"}


class IntakeError(ValueError):
    """계획을 다시 물어도 원장을 읽을 수 없음 → 실행을 멈춘다."""


# ── 계획 (에이전트 답) ─────────────────────────────────────────────────
class ColumnPick(BaseModel):
    field: str
    header: str | None = None


class TotalRow(BaseModel):
    ledger: Literal["sales", "expense"]
    period: str  # "year" 또는 "YYYY-MM"
    row_label: str


class SheetPlan(BaseModel):
    file: str
    sheet: str
    role: Role
    header_row: int | None = None
    columns: list[ColumnPick] = Field(default_factory=list)
    amount_includes_vat: bool | None = None
    date_order: Literal["ymd", "dmy", "mdy"] | None = None
    totals: list[TotalRow] = Field(default_factory=list)


class ReconCheck(BaseModel):
    """원장 합계 ↔ 대사 기준 행. passed=None은 대사할 수 없음 (행을 찾지 못함 등)."""

    ledger: Literal["sales", "expense"]
    period: str
    actual: int  # 원장 합계
    basis: str  # 파일·시트·행 이름
    basis_values: list[int] = Field(default_factory=list)
    passed: bool | None = None
    note: str | None = None


class IntakeResult(BaseModel):
    txns: list[Transaction]
    plan: list[SheetPlan]
    reconciliation: list[ReconCheck]
    issues: list[str] = Field(default_factory=list)  # 사람 검토로 보낼 것
    notes: list[str] = Field(default_factory=list)  # 기록만
    llm_usd: float = 0.0
    asked: int = 0  # 에이전트에게 물은 횟수 (캐시면 0)


# ── 시트 읽기 ─────────────────────────────────────────────────────────
@dataclass
class Sheet:
    file: str
    name: str  # CSV는 ""
    rows: list[list[Any]]  # 행 번호 = 인덱스 + 1


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _key(text: Any) -> str:
    return re.sub(r"\s+", "", _nfc(str(text))).casefold()


def _s(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def _read_csv(path: Path) -> list[list[Any]]:
    for enc in ("utf-8-sig", "cp949"):
        try:
            with path.open(encoding=enc, newline="") as f:
                return [[c if c != "" else None for c in r] for r in csv.reader(f)]
        except UnicodeDecodeError:
            continue
    raise IntakeError(f"{path.name}: 글자 인코딩을 읽을 수 없습니다.")


def load_sheets(data_dir: Path) -> list[Sheet]:
    """폴더 바로 아래의 정형 파일 전부 (하위 폴더 제외)."""
    sheets: list[Sheet] = []
    for p in sorted(data_dir.iterdir(), key=lambda x: x.name):
        if not p.is_file() or p.suffix.lower() not in SUFFIXES or p.name.startswith("~$"):
            continue
        name = _nfc(p.name)
        if p.suffix.lower() == ".csv":
            sheets.append(Sheet(name, "", _read_csv(p)))
            continue
        wb = load_workbook(p, data_only=True, read_only=True)
        try:
            for ws in wb.worksheets:
                sheets.append(Sheet(name, _nfc(ws.title), [list(r) for r in ws.iter_rows(values_only=True)]))
        finally:
            wb.close()
    return sheets


def _cell(value: Any, limit: int) -> str:
    if isinstance(value, datetime):
        text = value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    elif isinstance(value, date):
        text = value.isoformat()
    else:
        text = _s(value) or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def preview(sheet: Sheet, rows: int, limit: int, small: int = 0) -> str:
    rows = len(sheet.rows) if len(sheet.rows) <= small else rows
    head = f"[파일 {sheet.file} · 시트 {sheet.name or '(CSV)'} · 전체 {len(sheet.rows)}행]"
    lines = [head]
    for i, r in enumerate(sheet.rows[:rows], start=1):
        vals = list(r)
        while vals and vals[-1] is None:
            vals.pop()
        lines.append(f"행 {i}: " + (" | ".join(_cell(v, limit) for v in vals) if vals else "(빈 행)"))
    return "\n".join(lines)


# ── 값 변환 ───────────────────────────────────────────────────────────
_ORDERS = {
    "ymd": ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%Y%m%d", "%Y년%m월%d일"),
    "dmy": ("%d-%m-%Y", "%d.%m.%Y", "%d/%m/%Y"),
    "mdy": ("%m-%d-%Y", "%m.%d.%Y", "%m/%d/%Y"),
}


def parse_date(value: Any, order: str | None = None) -> date | None:
    """날짜 값 → date. 해석할 수 없으면 ValueError. 순서가 모호한데 지정이 없으면 ValueError."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = re.sub(r"\s+", "", str(value).strip().split("T")[0])
    text = re.sub(r"(\d)(\d{2}:\d{2}(:\d{2})?)$", r"\1", text)  # 뒤에 붙은 시각
    text = text.rstrip(".")
    orders = [order] if order else ["ymd", "dmy", "mdy"]
    found = set()
    for o in orders:
        for fmt in _ORDERS[o]:
            try:
                found.add(datetime.strptime(text, fmt).date())
            except ValueError:
                continue
    if len(found) == 1:
        return found.pop()
    raise ValueError(f"날짜 {value!r}" + (" 순서가 모호함" if found else " 해석 불가"))


def parse_number(value: Any) -> int | None:
    """금액·수량 → 정수. 쉼표·통화 표시를 빼고, 괄호는 음수로. 해석할 수 없으면 ValueError."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"숫자 {value!r} 해석 불가")
    if isinstance(value, (int, float)):
        return int(round(value))
    text = re.sub(r"[,\s원₩]|KRW", "", str(value))
    if text in ("", "-"):
        return None
    negative = text.startswith("(") and text.endswith(")")
    number = float(text.strip("()"))
    return -int(round(number)) if negative else int(round(number))


# ── ② 실행: 원장 시트 → 거래 ───────────────────────────────────────────
def read_ledger(sheet: Sheet, plan: SheetPlan, cols: dict[str, Any], cfg: dict[str, Any]
                ) -> tuple[list[Transaction], list[str], list[str], list[str]]:
    """계획대로 원장 시트를 읽는다. → (거래, 계획 오류, 사람 검토, 기록)"""
    where = f"{sheet.file}" + (f"·{sheet.name}" if sheet.name else "")
    ledger = LEDGER_OF[plan.role]
    spec = cols["ledgers"][ledger]
    allowed = spec["required"] + spec["optional"]
    h = plan.header_row
    if not h or not 1 <= h <= len(sheet.rows):
        return [], [f"{where}: 헤더 행 {h}이(가) 시트 범위(1~{len(sheet.rows)}) 밖"], [], []

    index = {_key(v): i for i, v in enumerate(sheet.rows[h - 1]) if _s(v)}
    mapping: dict[str, int] = {}
    headers: dict[str, str] = {}
    errors: list[str] = []
    for c in plan.columns:
        if not c.header or c.field not in allowed:
            continue
        i = index.get(_key(c.header))
        if i is None:
            errors.append(f"{where}: 열 '{c.header}'이(가) {h}행에 없음")
        else:
            mapping[c.field], headers[c.field] = i, c.header
    missing = [f for f in spec["required"] if f not in mapping]
    if missing:
        errors.append(f"{where}: 필수 필드 {missing}의 열을 정하지 않음")
    used = defaultdict(list)
    for f, i in mapping.items():
        used[i].append(f)
    errors += [f"{where}: 한 열이 여러 필드에 쓰임 {fs}" for fs in used.values() if len(fs) > 1]
    if errors:
        return [], errors, [], []

    vat = 1 + cfg["vat_rate"] if plan.amount_includes_vat else None
    foreign = {_key(x) for x in cols["foreign_labels"]}
    bad: dict[str, list[int]] = defaultdict(list)  # 필드 → 해석 못 한 행
    empty: dict[str, list[int]] = defaultdict(list)  # 필수 필드 → 값이 빈 행
    seen: dict[str, int] = defaultdict(int)  # 필드 → 값이 있는 행 수
    txns: list[Transaction] = []
    skipped = 0
    for n, r in enumerate(sheet.rows[h:], start=h + 1):
        def get(f: str) -> Any:
            i = mapping.get(f)
            return r[i] if i is not None and i < len(r) else None

        txn_id = _s(get("txn_id"))
        if not txn_id:
            if _numbers(r):
                skipped += 1  # 전표번호 없이 숫자만 있는 행 (합계 행 등)
            continue
        rec: dict[str, Any] = {"txn_id": txn_id, "ledger": ledger, "source": SourceRef(file=sheet.file, sheet=sheet.name, row=n)}
        broken = False
        for f in mapping:
            if f == "txn_id":
                continue
            v = get(f)
            if v is not None and v != "":
                seen[f] += 1
            try:
                if f in _DATES:
                    rec[f] = parse_date(v, plan.date_order)
                elif f in _NUMERIC:
                    rec[f] = parse_number(v)
                elif f == "domestic_foreign":
                    rec["is_foreign"] = None if _s(v) is None else _key(v) in foreign
                else:
                    rec[f] = _s(v)
            except ValueError:
                bad[f].append(n)
                rec[f] = None
            if f in spec["required"] and rec.get(f) is None:
                if n not in bad[f]:
                    empty[f].append(n)
                broken = True
        if broken:
            continue
        if vat and rec.get("amount") is not None:
            rec["amount"] = int(round(rec["amount"] / vat))
        txns.append(Transaction(**{k: v for k, v in rec.items() if k != "domestic_foreign"}))

    issues, notes = [], []
    for f, rows in bad.items():
        rate = 1 - len(rows) / max(seen[f], 1)
        msg = f"'{headers[f]}' 열을 {f}로 읽지 못한 행 {len(rows)}개 (예: {rows[:3]}행)"
        if rate < cfg["min_parse_rate"]:
            errors.append(f"{where}: {msg} → 이 열이 {f}가 아님")
        elif f in spec["required"]:
            issues.append(f"{where}: {msg} → 그 거래는 읽지 않음")
        else:
            notes.append(f"{where}: {msg} → 그 값만 비움")
    for f, rows in empty.items():
        issues.append(f"{where}: '{headers[f]}' 값이 빈 거래 행 {len(rows)}개 (예: {rows[:3]}행) → 그 거래는 읽지 않음")
    if not txns and not errors:
        errors.append(f"{where}: 전표번호가 있는 거래 행이 없음")
    if skipped:
        notes.append(f"{where}: 전표번호 없이 숫자만 있는 행 {skipped}개는 거래가 아닌 것으로 봄 (합계 행 등)")
    if vat:
        notes.append(f"{where}: 금액이 부가세 포함이라 공급가액으로 바꿈 (÷{vat:g})")
    return txns, errors, issues, notes


# ── ③ 검증: 합계 대사 ─────────────────────────────────────────────────
def _numbers(row: list[Any]) -> list[int]:
    out = []
    for v in row:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            out.append(int(round(v)))
        elif isinstance(v, str):
            try:
                n = parse_number(v)
            except ValueError:
                continue
            if n is not None:
                out.append(n)
    return out


def reconcile(plans: list[SheetPlan], sheets: dict[tuple[str, str], Sheet], txns: list[Transaction],
              year: int) -> list[ReconCheck]:
    """계획의 합계 행마다 원장 합계가 그 행에 있는지 본다."""
    sums: dict[tuple[str, str], int] = defaultdict(int)
    for t in txns:
        kind = "sales" if t.ledger == "AR" else "expense"
        if t.date.year == year:
            sums[(kind, "year")] += t.amount
        sums[(kind, f"{t.date:%Y-%m}")] += t.amount
    checks = []
    for p in plans:
        sheet = sheets.get((p.file, p.sheet))
        if sheet is None:
            continue
        for tot in p.totals:
            basis = f"{p.file}" + (f"·{p.sheet}" if p.sheet else "") + f" '{tot.row_label}'"
            period = tot.period if tot.period == "year" or re.fullmatch(r"\d{4}-\d{2}", tot.period) else None
            actual = sums.get((tot.ledger, period), 0) if period else 0
            row = next((r for r in sheet.rows if any(_s(v) and _key(v) == _key(tot.row_label) for v in r)), None)
            if period is None:
                checks.append(ReconCheck(ledger=tot.ledger, period=tot.period, actual=0, basis=basis,
                                         note="기간을 해석할 수 없음 (year 또는 YYYY-MM)"))
            elif row is None:
                checks.append(ReconCheck(ledger=tot.ledger, period=period, actual=actual, basis=basis,
                                         note="시트에서 이 이름의 행을 찾지 못함"))
            else:
                values = _numbers(row)
                checks.append(ReconCheck(ledger=tot.ledger, period=period, actual=actual, basis=basis,
                                         basis_values=values, passed=any(abs(v - actual) <= 1 for v in values)))
    return checks


def _recon_text(c: ReconCheck) -> str:
    head = f"{LABEL[c.ledger]} {'연간' if c.period == 'year' else c.period} 합계 {c.actual:,}원 ↔ {c.basis}"
    return f"{head}: {c.note}" if c.note else f"{head}의 값 {[f'{v:,}' for v in c.basis_values]}에 없음"


# ── ① 에이전트 계획 ───────────────────────────────────────────────────
def _fields_text(cols: dict[str, Any]) -> str:
    lines = []
    for ledger, label in (("AR", "매출원장"), ("AP", "비용원장")):
        spec = cols["ledgers"][ledger]
        for kind, fields in (("필수", spec["required"]), ("선택", spec["optional"])):
            lines.append(f"{label} {kind}: " + ", ".join(f"{f}({cols['fields'][f]['description']})" for f in fields))
    return "\n".join(lines)


def plan_schema(cols: dict[str, Any]) -> dict[str, Any]:
    column = {"type": "object", "additionalProperties": False,
              "properties": {"field": {"type": "string", "enum": list(cols["fields"])},
                             "header": {"type": ["string", "null"]}},
              "required": ["field", "header"]}
    total = {"type": "object", "additionalProperties": False,
             "properties": {"ledger": {"type": "string", "enum": ["sales", "expense"]},
                            "period": {"type": "string"}, "row_label": {"type": "string"}},
             "required": ["ledger", "period", "row_label"]}
    sheet = {"type": "object", "additionalProperties": False, "properties": {
        "file": {"type": "string"}, "sheet": {"type": "string"},
        "role": {"type": "string", "enum": ["sales_ledger", "expense_ledger", "reconciliation", "unused"]},
        "header_row": {"type": ["integer", "null"]},
        "columns": {"type": "array", "items": column},
        "amount_includes_vat": {"type": ["boolean", "null"]},
        "date_order": {"type": ["string", "null"], "enum": ["ymd", "dmy", "mdy", None]},
        "totals": {"type": "array", "items": total}},
        "required": ["file", "sheet", "role", "header_row", "columns", "amount_includes_vat", "date_order", "totals"]}
    return {"type": "object", "additionalProperties": False,
            "properties": {"sheets": {"type": "array", "items": sheet}}, "required": ["sheets"]}


def _prompt(sheets: list[Sheet], year: int, cols: dict[str, Any], cfg: dict[str, Any], feedback: str | None) -> str:
    parts = [f"결산 연도: {year}", "시트 이름이 없는 CSV는 sheet를 빈 문자열로 적는다.", "", "[필드]", _fields_text(cols)]
    if feedback:
        parts += ["", "[이전 계획의 검증 실패 — 고쳐서 전체 계획을 다시 답한다]", feedback]
    parts += ["", "[시트 미리보기]"] + [preview(s, cfg["preview_rows"], cfg["preview_cell_chars"], cfg["small_sheet_rows"]) for s in sheets]
    return "\n".join(parts)


def _cache_key(data_dir: Path, sheets: list[Sheet], cfg: dict[str, Any], cols: dict[str, Any]) -> str:
    s = load_llm_settings()
    parts = [s.model, s.effort, str(cfg["prompts"]["version"]), hashlib.sha256(cfg["prompts"]["plan"].encode()).hexdigest(),
             hashlib.sha256(_fields_text(cols).encode()).hexdigest()]
    for f in sorted({sh.file for sh in sheets}):
        parts.append(f + ":" + hashlib.sha256((data_dir / f).read_bytes()).hexdigest())
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def _parse_plan(raw: dict[str, Any], sheets: dict[tuple[str, str], Sheet]) -> tuple[list[SheetPlan], list[str], list[str]]:
    plans, errors, notes = [], [], []
    seen = set()
    for item in raw.get("sheets", []):
        p = SheetPlan.model_validate({**item, "file": _nfc(item["file"]), "sheet": _nfc(item["sheet"])})
        k = (p.file, p.sheet)
        if k not in sheets:
            errors.append(f"계획의 시트 {p.file}·{p.sheet}이(가) 입력에 없음")
            continue
        if k in seen:
            errors.append(f"시트 {p.file}·{p.sheet}의 계획이 두 번 있음")
            continue
        seen.add(k)
        plans.append(p)
    for k in sheets:
        if k not in seen:
            notes.append(f"{k[0]}·{k[1]}: 계획에 없어 쓰지 않음")
    return plans, errors, notes


# ── 진입점 ────────────────────────────────────────────────────────────
def _execute(plans: list[SheetPlan], sheets: dict[tuple[str, str], Sheet], year: int,
             cols: dict[str, Any], cfg: dict[str, Any]):
    txns: list[Transaction] = []
    errors, issues, notes = [], [], []
    for p in plans:
        if p.role in LEDGER_OF:
            t, e, i, n = read_ledger(sheets[(p.file, p.sheet)], p, cols, cfg)
            txns += t
            errors += e
            issues += i
            notes += n
    if not any(p.role in LEDGER_OF for p in plans):
        errors.append("원장 시트를 하나도 정하지 않음")
    ids = defaultdict(list)
    for t in txns:
        ids[t.txn_id].append(f"{t.source.file}·{t.source.sheet}")
    dup = {i: w for i, w in ids.items() if len(w) > 1}
    if dup:
        sample = list(dup.items())[:3]
        errors.append(f"전표번호 {len(dup)}개가 원장 행에 두 번 이상 나옴 (예: {sample}) → 같은 거래를 두 시트에서 읽었거나 전표번호 열이 아님")
    recon = reconcile(plans, sheets, txns, year)
    return txns, errors, issues, notes, recon


def run_intake(data_dir: Path, year: int, ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR) -> IntakeResult:
    cfg = load_yaml("intake.yaml")
    cols = load_yaml("columns.yaml")
    sheet_list = load_sheets(data_dir)
    if not sheet_list:
        raise IntakeError(f"{data_dir}: 엑셀·CSV 파일이 없습니다.")
    sheets = {(s.file, s.name): s for s in sheet_list}
    schema = plan_schema(cols)
    path = cache_dir / f"{_cache_key(data_dir, sheet_list, cfg, cols)}.json" if cache_dir else None
    cached = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None

    usd, asked, feedback = 0.0, 0, None
    for attempt in range(1 + cfg["plan_retries"]):
        if attempt == 0 and cached is not None:
            raw = cached
        else:
            raw, cost = ask(cfg["prompts"]["plan"], _prompt(sheet_list, year, cols, cfg, feedback), schema, "intake_plan")
            usd, asked = usd + cost, asked + 1
        plans, plan_errors, plan_notes = _parse_plan(raw, sheets)
        txns, errors, issues, notes, recon = _execute(plans, sheets, year, cols, cfg)
        errors = plan_errors + errors
        problems = errors + [_recon_text(c) for c in recon if c.passed is not True]
        if not problems or (attempt == 0 and cached is not None and not errors):
            break  # 캐시는 마지막 계획이므로 대사만 맞지 않으면 다시 묻지 않는다
        feedback = "\n".join(f"- {p}" for p in problems)

    if errors:
        raise IntakeError("원장을 읽을 수 없습니다: " + "; ".join(errors))
    if path and asked:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    issues += [f"대사 불일치: {_recon_text(c)}" for c in recon if c.passed is False]
    issues += [f"대사 불가: {_recon_text(c)}" for c in recon if c.passed is None]
    for kind in ("sales", "expense"):
        has_ledger = any(KIND_OF.get(p.role) == kind for p in plans)
        if has_ledger and not any(c.ledger == kind and c.period == "year" and c.passed for c in recon):
            notes.append(f"{LABEL[kind]}: 연간 합계를 맞춰 볼 기준이 없거나 맞지 않음")
    outside = sum(t.date.year != year for t in txns)
    if outside:
        issues.append(f"결산 연도({year}) 밖 거래 {outside}건")
    return IntakeResult(txns=txns, plan=plans, reconciliation=recon, issues=issues, notes=plan_notes + notes,
                        llm_usd=round(usd, 6), asked=asked)
