"""그래프 결과 채점: 2번 판정(과 계산)을 평가자 전용 정답과 비교한다 (평가 전용, LLM 호출 없음).

실행 코드·프롬프트는 정답을 읽지 않는다. 이 도구만 `<세트>/평가자전용/`의 Ground_Truth.json,
거래별_정답라벨.csv, 조정분개.csv를 읽는다.

    python tools/evaluation/score_review.py outputs/graph/<실행 폴더> [...]
    (그래프를 --no-opinion으로 돌린 결과로 충분하다. 3·4번 결과는 보지 않는다)

정답 사례는 거래번호로 시스템 결과와 잇는다. 시스템 결론은 사례 거래에 걸린 판정으로 정한다.
| 시스템 결론 | 조건 |
| --- | --- |
| 오류 | 오류 의심 판정이 있음 (계산 결과가 있으면 계산을 마친 것만) |
| 사람 검토 | 판단 필요, 또는 오류 의심이지만 검토 단위가 사람에게 넘어감·계산 확정 못 함 |
| 자료요청 | 자료 부족, 계산 보류 |
| 적정 | 위가 없음 |

금액은 2번 결과의 계산(adjustments)으로 센다: 사례 거래에 걸린 계산 금액 중 하나가
조정분개의 주 분개 금액과 같으면 일치.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from pathlib import Path

from journal_entries import compare_entries

# 정답 분류 → 맞다고 보는 시스템 결론
EXPECTED = {"오류": {"오류"}, "정상": {"적정"}, "증빙 부족·상충": {"자료요청", "사람 검토"}}


def _answers(data_dir: Path) -> tuple[list[dict], dict[str, dict], dict[str, int]]:
    root = (data_dir.parent if data_dir.name == "INPUT" else data_dir) / "평가자전용"
    cases = json.loads((root / "Ground_Truth.json").read_text(encoding="utf-8"))["cases"]
    with open(root / "거래별_정답라벨.csv", encoding="utf-8-sig") as f:
        labels = {r["txn_id"]: r for r in csv.DictReader(f)}
    amounts: dict[str, int] = {}
    with open(root / "조정분개.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):  # 사례의 주 분개(가장 큰 금액)를 시스템 금액과 비교한다
            amounts[r["case_id"]] = max(amounts.get(r["case_id"], 0), abs(int(r["amount_krw"])))  # 음수 전표(환급 등)는 크기로
    return cases, labels, amounts


def _system(run: Path) -> tuple[dict[str, list[tuple[str, dict]]], list[dict]]:
    review = json.loads((run / "2_contract_review_result.json").read_text(encoding="utf-8"))
    adjs = review.get("adjustments", [])  # 수정 금액은 2번 계산 단계가 2번 결과에 함께 둔다
    calc_status = {(a["review_id"], a["assertion"], tuple(a["txn_ids"]), a.get("finding_id")): a["status"] for a in adjs}
    by_txn: dict[str, list[tuple[str, dict]]] = {}
    for r in review["reviews"]:
        for f in r["findings"]:
            if f["status"] == "ok":
                continue
            # 그래프 인계와 같은 규칙: 계산 보류는 자료요청, 사람에게 넘어간 단위·계산 확정 못 함은 사람 검토
            status = calc_status.get((r["review_id"], f["assertion"], tuple(f["txn_ids"]), f.get("finding_id")))
            kind = "자료요청" if f["status"] == "insufficient" or status == "pending" else \
                "사람 검토" if r.get("needs_human") or status == "review" or f["status"] == "judgment" \
                else "오류"
            for i in f["txn_ids"]:
                by_txn.setdefault(i, []).append((kind, f))
    return by_txn, adjs


def _conclusion(kinds: set[str]) -> str:
    if "사람 검토" in kinds:
        return "사람 검토"
    if "오류" in kinds:
        return "오류"
    return "자료요청" if "자료요청" in kinds else "적정"


def score(run: Path) -> dict:
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    cases, labels, amounts = _answers(Path(summary["data_dir"]))
    by_txn, adjs = _system(run)
    review = json.loads((run / "2_contract_review_result.json").read_text(encoding="utf-8"))
    matching = json.loads((run / "1_matching_result.json").read_text(encoding="utf-8"))
    unit_of = {i: r["review_id"] for r in review["reviews"] for i in r["txn_ids"]}
    requested = {i for d in matching.get("data_requests", []) for i in [d.get("txn_id")] if i}
    rows = []
    for c in cases:
        ids = set(c["transaction_ids"])
        kinds = {k for i in ids for k, _ in by_txn.get(i, [])}
        got = _conclusion(kinds)
        done = [a["amount"] for a in adjs if a["status"] == "done" and ids & set(a["txn_ids"])]
        want = amounts.get(c["case_id"])
        rows.append({
            "case": c["case_id"], "정답": c["classification"], "쟁점": c["issue_type"], "시스템": got,
            "맞음": got in EXPECTED[c["classification"]],
            "탐지": got in ("오류", "사람 검토"),  # 오류 사례: 결론을 냈거나 오류로 사람에게 올림 (자료요청은 아님)
            "금액": done, "정답 금액": want if c["classification"] == "오류" else None,
            "금액 일치": (want in done) if c["classification"] == "오류" and done else None,
            "분개 검증": compare_entries(c, review),
            "판정": sorted({f"{f['assertion']}:{k}" for i in ids for k, f in by_txn.get(i, [])}),
            # 원인 추적용: 시스템이 이 거래들을 어느 검토 단위로 봤는가 (매칭에서 문서가 없으면 그 표시)
            "검토 단위": sorted({unit_of.get(i, "매칭 자료요청" if i in requested else "없음") for i in ids}),
        })
    # 사례 없는 거래 (세트에 따라 열 이름이 case_id 또는 여러 사례를 ;로 적는 case_ids)
    background = [i for i, r in labels.items() if not (r.get("case_id") or r.get("case_ids"))]
    false_pos = sorted({i for i in background for k, _ in by_txn.get(i, []) if k in ("오류", "사람 검토")})
    requests = sorted({i for i in background for k, _ in by_txn.get(i, []) if k == "자료요청"})
    by_class = Counter((r["정답"], r["맞음"]) for r in rows)
    errors = [r for r in rows if r["정답"] == "오류"]
    return {
        "run": run.name,
        "사례 맞음": f"{sum(r['맞음'] for r in rows)}/{len(rows)}",
        "분류별 맞음": {k: f"{by_class[(k, True)]}/{by_class[(k, True)] + by_class[(k, False)]}" for k in EXPECTED},
        "오류 탐지 (결론 또는 사람 검토)": f"{sum(r['탐지'] for r in errors)}/{len(errors)}",
        # 아무도 다시 보지 않는 실패: 정답이 오류·증빙 부족인데 시스템이 적정으로 종결
        "놓침 (적정으로 종결)": sum(r["시스템"] == "적정" and r["정답"] != "정상" for r in rows),
        "판단 필요 판정 수": sum(f["status"] == "judgment" for r in review["reviews"] for f in r["findings"]),
        "검증 엇갈림 → 회계사 확인": sum(a["status"] == "review" for a in adjs),
        "오류 금액 일치": f"{sum(bool(r['금액 일치']) for r in errors)}/{len(errors)}" if adjs else "계산 없음",
        "배경 거래 오탐 (오류·사람 검토)": len(false_pos), "배경 거래 자료요청": len(requests),
        "배경 거래 수": len(background), "오탐 거래": false_pos[:20],
        "사례": rows,
    }


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    for arg in sys.argv[1:]:
        print(json.dumps(score(Path(arg).resolve()), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
