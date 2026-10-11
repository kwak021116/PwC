"""GT 4건이 '맞는 이유'로 넘어갔는지 본다 (평가 전용, 런타임 코드는 GT를 읽지 않는다).

    uv run python tools/evaluation/eval_reasons.py              # 최근 실행
    uv run python tools/evaluation/eval_reasons.py --runs 3

GT의 '정답'은 3단계(Evidence Review)의 결론이다. Screening이 맞는 이유로 넘겼는지는 그 결론을 확인하려면
3단계가 무엇을 봐야 하는지로 판단한다: (1) 그 이유를 가리키는 분석 절차·이상 항목이 Case에 있는가,
(2) 확인할 자료(docs_to_check)가 그 결론을 확인할 수 있는 자료를 가리키는가.
아래 기대치는 평가자가 GT 결론에서 정한 것이며 런타임 코드·프롬프트에는 들어가지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_screening import RUNS, _norm, gt_cases  # noqa: E402

# GT 결론 → Screening에서 기대하는 이유(분석 절차 또는 이상 항목 키워드)와 확인 자료 키워드
EXPECT = {
    "C001": {"conclusion": "기간귀속 조정 검토",
             "reason": ["T2", "결산일", "기간"], "docs": ["출고", "인도", "납품", "선적", "검수", "운송"]},
    "C002": {"conclusion": "리베이트 반영 검토",
             "reason": ["T4", "T3", "A7", "계약", "조건"], "docs": ["계약", "약정", "할인", "장려", "리베이트"]},
    "C003": {"conclusion": "정상 유지보수 거래 (3단계에서 정상 확인)",
             "reason": ["T4", "반복", "유사"], "docs": ["유지보수", "계약", "작업", "용역", "검수"]},
    "C004": {"conclusion": "핵심 계약조건 부족으로 판단 불가",
             "reason": ["T5", "신규", "해외"], "docs": ["계약", "인도조건", "Incoterms", "선적", "조건"]},
}


def _has(text: str, words: list[str]) -> list[str]:
    return [w for w in words if w.lower() in text.lower()]


def evaluate(run: Path, gt: dict[str, str]) -> bool:
    result = json.loads((run / "02_screening_result.json").read_text(encoding="utf-8"))
    print(f"\n[{run.name}]")
    ok_all = True
    for cid, key in gt.items():
        cases = [c for c in result["cases"] if key in _norm(c["counterparty_name"])]
        exp = EXPECT[cid]
        if not cases:
            print(f"  X {cid}: 넘어가지 않음 (GT 결론: {exp['conclusion']})")
            ok_all = False
            continue
        reason_text = " ".join(f"{f['technique']} {f['description']}" for c in cases for f in c["findings"])
        reason_text += " " + " ".join(f"{' '.join(c['facts'])} {c['selection_reason']}" for c in cases)
        docs_text = " ".join(d for c in cases for d in c["docs_to_check"])
        r_hit, d_hit = _has(reason_text, exp["reason"]), _has(docs_text, exp["docs"])
        ok = bool(r_hit) and bool(d_hit)
        ok_all &= ok
        print(f"  {'O' if ok else '△'} {cid} {cases[0]['counterparty_name']} — GT 결론: {exp['conclusion']}")
        for c in cases:
            techs = ", ".join(dict.fromkeys(f["technique"] for f in c["findings"]))
            print(f"      [{c['perspective']}/{c['review_priority']}/{c['decided_by']}] 절차: {techs} · "
                  f"{c['selection_reason'][:100]}")
            print(f"        확인 자료: {', '.join(c['docs_to_check']) or '-'}")
        print(f"      이유 일치: {r_hit or '없음'} · 자료 일치: {d_hit or '없음'}")
    return ok_all


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()
    runs = sorted(p for p in RUNS.iterdir() if (p / "02_screening_result.json").exists())[-args.runs:]
    results = [evaluate(r, gt_cases()) for r in runs]
    print(f"\n결과: 맞는 이유로 넘어감 {sum(results)}/{len(results)} 실행")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
