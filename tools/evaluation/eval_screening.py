"""Screening 결과를 강사용 Ground Truth와 비교한다 (평가 전용, 런타임 코드는 GT를 읽지 않는다).

    uv run python tools/evaluation/eval_screening.py                 # 최근 실행 1개 평가
    uv run python tools/evaluation/eval_screening.py --runs 3        # 최근 실행 3개 평가 (반복 안정성)

판정 기준 (To-Be 2 범위, 재현율 우선): GT 4개 Case의 거래처가 하나 이상의 Case로 넘어갔는가.
GT가 아닌 Case는 실패로 보지 않고 건수만 보고한다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GT_PATH = ROOT / "_강사용" / "Ground_Truth.json"
RUNS = ROOT / "outputs" / "runs"


def _norm(text: str) -> str:
    return re.sub(r"[\s㈜()]|Ltd\.?|Inc\.?|주식회사", "", text).lower()


def gt_cases() -> dict[str, str]:
    """{case_id: 거래처 키워드}. GT '거래' 필드의 금액 앞 부분을 거래처명으로 쓴다."""
    gt = json.loads(GT_PATH.read_text(encoding="utf-8"))
    return {cid: _norm(re.split(r"\s+(?:연간\s+)?[\d.]+억", c["거래"])[0]) for cid, c in gt.items()}


def evaluate(run_dir: Path, gt: dict[str, str]) -> dict:
    result = json.loads((run_dir / "02_screening_result.json").read_text(encoding="utf-8"))
    hits: dict[str, list[dict]] = {cid: [] for cid in gt}
    extra = []
    for c in result["cases"]:
        matched = [cid for cid, key in gt.items() if key in _norm(c["counterparty_name"])]
        for cid in matched:
            hits[cid].append(c)
        if not matched:
            extra.append(c)
    return {"run": run_dir.name, "hits": hits, "extra": extra, "stats": result["stats"]}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()

    gt = gt_cases()
    run_dirs = sorted(p for p in RUNS.iterdir() if (p / "02_screening_result.json").exists())[-args.runs:]
    if not run_dirs:
        print("평가할 Screening 결과가 없습니다.")
        return 1

    all_pass = True
    for rd in run_dirs:
        r = evaluate(rd, gt)
        found = sum(1 for v in r["hits"].values() if v)
        all_pass &= found == len(gt)
        st = r["stats"]
        print(f"\n[{r['run']}] GT 포함 {found}/{len(gt)} · Case {st['cases']}건 "
              f"(거래처 {st['counterparties_with_cases']}/{st['total_counterparties']}곳) · "
              f"GT 외 Case {len(r['extra'])}건 · 판단 보류 {st['judgment_failed']}건")
        for cid, cases in r["hits"].items():
            if cases:
                desc = ", ".join(f"{c['perspective']}[{c['review_priority']}] {len(c['txn_ids'])}건" for c in cases)
                print(f"  O {cid} {cases[0]['counterparty_name']}: {desc}")
            else:
                print(f"  X {cid} 후보에 없음")
    print(f"\n결과: {'PASS' if all_pass else 'FAIL'} (모든 실행에서 GT 4건 포함 여부)")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
