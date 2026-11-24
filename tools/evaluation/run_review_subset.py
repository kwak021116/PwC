"""지정한 검토 단위만 2번 검토부터 다시 실행한다 (빠른 확인용. 전체 평가를 대신하지 않는다).

지난 실행의 체크포인트(checkpoint_state.json)에서 0번 거래·1번 매칭 결과를 그대로 읽고,
지정한 검토 단위(review_id)만 2번 에이전트로 다시 검토한 뒤 인계 규칙(handoff.route)으로 분류한다.
0·1번 코드가 바뀌었다면 이 도구로 확인할 수 없다. 정답은 읽지 않는다 (채점은 따로 한다).

예:
  .venv/bin/python tools/evaluation/run_review_subset.py \
      --run .tmp/abc-followup-20261124-58b7f00a/results/C \
      --input "/Users/hoje/Downloads/세트C_설비유통_400거래/INPUT" \
      --units "계약 C-WA-2026-010" "계약 C-LE-2025-001" --repeat 3 --output .tmp/subset/C
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from atech_review.config import load_yaml  # noqa: E402
from atech_review.contract_review.agent import run_agent_review  # noqa: E402
from atech_review.contract_review.unit import build_units  # noqa: E402
from atech_review.contract_review_schema import ContractReviewResult  # noqa: E402
from atech_review.document_reader import read_pdf  # noqa: E402
from atech_review.graph.handoff import route  # noqa: E402
from atech_review.matching_schema import MatchingResult  # noqa: E402
from atech_review.schema import Transaction  # noqa: E402
from llm_runtime import reset_budget, spent_usd  # noqa: E402


def outcome(review_id: str, routed) -> list[str]:
    """화면의 분류와 같은 말로: 종결 / 자료요청 / 회계사 확인 / 조정 후보."""
    out = [f"조정 후보 {p.case.case_id}" for p in routed.packages if p.case.facts.get("review_id") == review_id]
    out += [("자료요청" if h["state"] == "hold" else "회계사 확인") + f": {h['reason'][:160]}"
            for h in routed.human if h["review_id"] == review_id]
    out += ["종결(적정)" for c in routed.closed if c["review_id"] == review_id]
    return out or ["판정 없음"]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True, type=Path, help="지난 실행 결과 폴더 (checkpoint_state.json이 있는 곳)")
    p.add_argument("--input", required=True, type=Path, help="그 세트의 INPUT 폴더 (PDF만 읽는다)")
    p.add_argument("--units", nargs="+", required=True, help="다시 검토할 review_id")
    p.add_argument("--repeat", type=int, default=1, help="같은 코드로 반복할 횟수 (흔들림 확인)")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")
    cp = json.loads((args.run / "checkpoint_state.json").read_text(encoding="utf-8"))
    txns = [Transaction.model_validate(t) for t in cp["txns"]]
    matching = MatchingResult.model_validate(cp["matching"])
    closing = date.fromisoformat(str(cp["closing"])[:10])
    units = [u for u in build_units(txns, matching) if u.review_id in set(args.units)]
    missing = sorted(set(args.units) - {u.review_id for u in units})
    if missing:
        raise SystemExit(f"체크포인트에 없는 검토 단위: {missing}")

    args.output.mkdir(parents=True, exist_ok=True)
    # macOS 폴더의 한글 파일명(NFD)과 체크포인트에 저장된 이름(NFC)을 맞춘다: NFC 이름의 링크 폴더를 만들어 읽는다.
    data_dir = args.output / "_input_nfc"
    data_dir.mkdir(exist_ok=True)
    for src in args.input.glob("*.pdf"):
        link = data_dir / unicodedata.normalize("NFC", src.name)
        if not link.exists():
            link.symlink_to(src.resolve())
    pdfs = {n: {pg.page: pg.text for pg in read_pdf(data_dir / n).pages}
            for n in sorted(x.name for x in data_dir.glob("*.pdf"))}
    needed = {f for u in units for f in [*u.contract_files, *u.evidence_files]}
    absent = sorted(needed - set(pdfs))
    if absent:
        raise SystemExit(f"INPUT 폴더에 없는 문서: {absent[:5]}")
    source = {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in [
        ROOT / "backend/src/atech_review/contract_review/agent.py", ROOT / "backend/config/contract_review.yaml"]}
    meta = {"run": str(args.run), "input": str(args.input), "units": args.units, "repeat": args.repeat,
            "closing": closing.isoformat(), "source_sha256": source, "reused": "0번 거래·1번 매칭 (체크포인트)"}
    (args.output / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    cfg = load_yaml("contract_review.yaml")
    summary = []
    for k in range(1, args.repeat + 1):
        reset_budget()
        t0 = time.perf_counter()
        reviews, adjustments, stats = run_agent_review(units, txns, matching, data_dir, closing, cfg)
        result = ContractReviewResult(reviews=reviews, adjustments=adjustments)
        routed = route(txns, result, closing, lambda f, pg: pdfs.get(f, {}).get(pg))
        (args.output / f"repeat{k}.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
        for r in reviews:
            amounts = [a.amount for a in adjustments if a.review_id == r.review_id and a.status == "done"]
            held = [a.formula[:120] for a in adjustments if a.review_id == r.review_id and a.status != "done"]
            row = {"repeat": k, "review_id": r.review_id, "outcome": outcome(r.review_id, routed),
                   "findings": [f"{f.assertion}:{f.status}" for f in r.findings], "amounts": amounts,
                   "held": held, "attempts": len(r.attempts), "needs_human": r.needs_human}
            summary.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
        print(f"[반복 {k}] {time.perf_counter() - t0:.0f}초, 호출 {stats['calls']}회, 약 ${spent_usd():.4f}", flush=True)
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
