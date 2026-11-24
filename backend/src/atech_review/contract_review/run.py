"""2번 계약·증빙 검토 실행 진입점 (LangGraph 노드와 CLI가 함께 쓴다)."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from llm_runtime import reset_budget

from ..config import PROJECT_ROOT, load_settings, load_yaml
from ..contract_review_schema import (
    BundleReview,
    ContractReviewResult,
    DataRequest,
    Finding,
)
from ..matching.documents import Ask
from ..matching_schema import MatchingResult
from ..schema import Transaction
from .agent import review_ask, run_agent_review
from .unit import build_units


class ContractReviewReport(BaseModel):
    """검토 과정 기록 (추적·평가용)."""

    units: int
    empty_contracts: int = 0  # 거래 0건이라 검토하지 않은 계약 묶음 (사람 검토)
    needs_human: int = 0
    dropped_by_source_check: int = 0  # 원문 대조·검증에서 버리거나 회계사 확인으로 넘긴 판정 수
    llm_usd: float = 0.0
    llm_calls: int = 0
    occurrence_rows_shown: dict[str, int] = {}  # 발생 오류에 증빙 행을 보여 준 뒤 유지·철회 수
    seconds: dict[str, float] = Field(default_factory=dict)  # 단계별 걸린 시간


def data_requests(matching: MatchingResult, reviews: list[BundleReview]) -> list[DataRequest]:
    """자료요청: 1번에서 문서가 없는 거래, 자료 부족 판정. 같은 단위·같은 자료는 한 건으로 묶는다."""
    requests = [DataRequest(txn_ids=[m.txn_id for m in matching.data_requests], item="계약서·이행 증빙",
                            reason="1번 매칭에서 연결된 문서가 없음")] if matching.data_requests else []
    for r in reviews:
        needed: dict[str, list[Finding]] = defaultdict(list)
        for f in r.findings:
            if f.status == "insufficient":
                needed[f.missing_item or ""].append(f)
        requests += [DataRequest(txn_ids=list(dict.fromkeys(t for f in fs for t in f.txn_ids)), item=item,
                                 reason=f"{r.review_id}: {fs[0].summary}") for item, fs in needed.items()]
    return requests


def run_contract_review(
    txns: list[Transaction], matching: MatchingResult, data_dir: Path, closing: date, *, ask: Ask = review_ask,
) -> tuple[ContractReviewResult, ContractReviewReport]:
    """검토 단위마다 에이전트가 원문 전체로 판단하고 코드가 검증·계산한다 (agent.py)."""
    cfg = load_yaml("contract_review.yaml")
    units = build_units(txns, matching)
    reviews, adjustments, st = run_agent_review(units, txns, matching, data_dir, closing, cfg, ask)
    result = ContractReviewResult(reviews=reviews, data_requests=data_requests(matching, reviews),
                                  adjustments=adjustments)
    report = ContractReviewReport(
        units=len(units), empty_contracts=sum(not b.transactions for b in matching.bundles),
        needs_human=sum(1 for r in reviews if r.needs_human), dropped_by_source_check=st["dropped"],
        llm_usd=round(st["usd"], 6), llm_calls=st["calls"], occurrence_rows_shown=st["occurrence_rows_shown"],
        seconds=st["seconds"])
    return result, report


def main(argv: list[str] | None = None) -> int:
    from ..intake import run_intake
    from ..matching.run import run_matching

    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="2번 계약·증빙 검토 (0·1번부터 실행)")
    p.add_argument("--data-dir", required=True, help="원장·PDF가 있는 입력 폴더 (평가자 전용 폴더는 넣지 않는다)")
    args = p.parse_args(argv)

    data_dir = Path(args.data_dir).resolve()
    settings = load_settings()
    reset_budget()
    intake = run_intake(data_dir, settings["closing_date"].year)  # 0번 원장 정규화
    for issue in intake.issues:
        print(f"[0번 사람 검토] {issue}")
    matching, _ = run_matching(intake.txns, data_dir)
    result, report = run_contract_review(intake.txns, matching, data_dir, settings["closing_date"])

    name = data_dir.parent.name if data_dir.name == "INPUT" else data_dir.name
    out = PROJECT_ROOT / "outputs" / "contract_review" / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "contract_review_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    (out / "contract_review_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(json.dumps({"stats": result.stats, "report": report.model_dump(), "output": str(out)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
