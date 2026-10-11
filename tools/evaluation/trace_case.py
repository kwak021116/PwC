"""실행 결과에서 거래처 1곳이 어떤 분석 절차로 모집단에 들어왔고 어떻게 판정됐는지 추적한다.

    uv run python tools/evaluation/trace_case.py <거래처코드> [<거래처코드> ...] [--run <run_id>]

run_id를 생략하면 가장 최근 실행을 쓴다. --stage population 실행 결과에서는 모집단까지만 보여준다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "outputs" / "runs"


def _load(run: Path, name: str):
    path = run / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def trace(run: Path, code: str) -> None:
    population = _load(run, "02_population.json") or {"items": []}
    triage = _load(run, "02_triage.json") or []
    result = _load(run, "02_screening_result.json") or {"cases": []}
    items = [i for i in population["items"] if i["counterparty_code"] == code]
    print(f"\n{'=' * 80}")
    if not items:
        print(f"■ {code}: 어느 분석 절차에도 걸리지 않음 → 모집단 밖")
        return
    print(f"■ {items[0]['counterparty_name']} ({code})")
    for item in items:
        p = item["perspective"]
        print(f"\n[{p}] 모집단 전표 {len(item['txn_ids'])}건")
        for f in item["findings"]:
            print(f"  분석 절차 [{f['technique']}] {f['description']}")
        rec = next((r for r in triage if r["row"]["perspective"] == p and r["row"]["counterparty_code"] == code), None)
        if rec is None:
            continue
        if rec["row"]["facts"]:
            print(f"  Code 점검: {' / '.join(f'{k} {v}' for k, v in rec['row']['facts'].items())}")
        d = rec["decision"]
        if rec["decided_by"] == "Code":
            print("  → Code 확정 (원장으로 설명할 수 없는 사실, AI에게 보내지 않음)")
        elif d is None:
            print(f"  AI 판정: 검산 실패로 제외하지 않음 — {' / '.join(rec['errors'])}")
        else:
            print(f"  AI 판정: {'정상 → 제외' if d['normal'] else '남김'} — {d['fact']}")
            for c in d["claims"]:
                target = c.get("txn_id") or c.get("counterparty_code") or ",".join(c.get("txn_ids") or [])
                extra = f" {c['field']}" if c.get("field") else ""
                print(f"    근거 사실(검산 통과): {c['type']}{extra} ({target}) = {c['value']}")
        case = next((c for c in result["cases"] if c["perspective"] == p and c["counterparty_code"] == code), None)
        if case:
            print(f"  → Case {case['case_id']} · 우선순위 {case['review_priority']} · 전표 {len(case['txn_ids'])}건 "
                  f"{case['total_amount']:,}원 · 확인할 자료: {', '.join(case['docs_to_check']) or '-'}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="+")
    ap.add_argument("--run")
    args = ap.parse_args()
    runs = sorted(p for p in RUNS.iterdir() if (p / "02_population.json").exists())
    run = RUNS / args.run if args.run else runs[-1]
    print(f"실행: {run.name}")
    for code in args.codes:
        trace(run, code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
