"""원본 데이터를 변형한 테스트 데이터셋을 만든다 (5주차 Test 2 조건 변경 등).

    uv run python tools/evaluation/make_variants.py            # outputs/variants/<이름>/ 에 생성
    uv run atech-review --data-dir outputs/variants/v1_price

원본(data/raw)은 수정하지 않는다.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "outputs" / "variants"
SALES = "2026_매출원장.xlsx"
EXPENSES = "2026_비용원장.xlsx"


def _copy(name: str) -> Path:
    d = OUT / name
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(RAW, d)
    return d


def _header(ws):
    for r in ws.iter_rows(max_row=10):
        if any(c.value == "전표번호" for c in r):
            return r[0].row, {c.value: c.column for c in r if c.value}
    raise ValueError("헤더 없음")


def v1_price(d: Path) -> str:
    """연중 거래 고객(B001)의 단가를 거래마다 ±1% 다르게 (연간 계약 조건은 그대로라고 가정)."""
    wb = load_workbook(d / SALES)
    ws = wb.worksheets[0]
    hr, h = _header(ws)
    k = 0
    for row in ws.iter_rows(min_row=hr + 1):
        if row[h["고객코드"] - 1].value == "B001":
            k += 1
            row[h["단가"] - 1].value = 250000 + (k % 3 - 1) * 2500
            row[h["공급가액"] - 1].value = row[h["수량"] - 1].value * row[h["단가"] - 1].value
    wb.save(d / SALES)
    return "B001 단가 ±1% 변동"


def v2_history(d: Path) -> str:
    """연말 매출 고객(C1031)에게 6월·9월 거래 이력 2건 추가 (검수 조건은 그대로라고 가정)."""
    wb = load_workbook(d / SALES)
    ws = wb.worksheets[0]
    hr, h = _header(ws)
    src = next(r for r in ws.iter_rows(min_row=hr + 1) if r[h["고객코드"] - 1].value == "C1031")
    for i, m in enumerate((6, 9)):
        v = [c.value for c in src]
        v[h["전표번호"] - 1] = f"AR-2606{m:02d}-9{i}"
        v[h["거래일"] - 1] = v[h["출고일"] - 1] = datetime(2026, m, 15)
        ws.append(v)
    wb.save(d / SALES)
    return "C1031 과거 거래 2건 추가 (재무요약 대사는 불일치하게 됨)"


def v3_headers(d: Path) -> str:
    """원장 열 이름을 동의어 사전에 없는 이름으로 변경 (AI 열 매핑 경로 확인)."""
    for file, renames in ((SALES, {"전표번호": "Slip#", "고객명": "매출처 상호", "공급가액": "공급 금액(원)"}),
                          (EXPENSES, {"전표번호": "Slip#", "적요": "내역 메모"})):
        wb = load_workbook(d / file)
        ws = wb.worksheets[0]
        hr, h = _header(ws)
        for old, new in renames.items():
            ws.cell(hr, h[old]).value = new
        wb.save(d / file)
    return "열 이름 변경: 전표번호→Slip#, 고객명→매출처 상호, 공급가액→공급 금액(원), 적요→내역 메모"


VARIANTS = {"v1_price": v1_price, "v2_history": v2_history, "v3_headers": v3_headers}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    for name, fn in VARIANTS.items():
        d = _copy(name)
        print(f"{name}: {fn(d)} → {d.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
