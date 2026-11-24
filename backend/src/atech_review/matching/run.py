"""1번 매칭 실행 진입점 (LangGraph 노드와 CLI가 함께 쓴다)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from llm_runtime import ask_json, reset_budget

from ..config import PROJECT_ROOT, load_settings, load_yaml
from ..matching_schema import DocumentFacts, MatchingResult
from ..schema import Transaction
from .assemble import assemble
from .context import attach_accounting_contexts
from .documents import CACHE_DIR, Ask, interpret_documents
from .link import Ambiguous, accounting_only, link_by_code
from .resolve import resolve_by_search


class MatchingReport(BaseModel):
    """매칭 과정 기록 (추적·평가용)."""

    documents: list[DocumentFacts]
    failed_documents: list[str] = Field(default_factory=list)  # 읽기·해석 실패 → 사람 검토
    code_links: int
    ambiguous: int
    resolved_by_agent: int
    accounting_contexts: int = 0
    unresolved: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    llm_usd: float = 0.0


def run_matching(
    txns: list[Transaction], data_dir: Path, *, ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR,
) -> tuple[MatchingResult, MatchingReport]:
    """원장 거래와 입력 폴더의 문서만으로 매칭한다 (거래-증빙 연결표는 쓰지 않는다)."""
    cfg = load_yaml("matching.yaml")
    ids = [t.txn_id for t in txns]
    facts, texts, usd_docs = interpret_documents(data_dir, ids, ask, cache_dir,
                                                 party_names=[t.counterparty_name for t in txns])

    code = link_by_code(txns, facts, cfg["date_window_days"])
    # 에이전트 검색 대상: 코드가 못 정한 줄 + 어느 거래에도 안 이어진 문서 (공통 정책·읽기 실패 문서 제외)
    already: dict[str, list[str]] = {}
    for link in code.links:
        already.setdefault(link.file_name, []).append(link.txn_id)
    pending = {a.file_name for a in code.ambiguous}
    items = code.ambiguous + [Ambiguous(f, None, "어느 거래에도 연결되지 않은 문서") for f, d in sorted(facts.items())
                              if f not in already and f not in pending and d.kind != "policy" and not d.read_error
                              and not accounting_only(d)]
    agent_links, unresolved, usd_resolve = resolve_by_search(items, facts, texts, txns, cfg, ask, already)
    result = assemble(txns, code.links + agent_links, facts)
    context_unresolved = attach_accounting_contexts(result, facts)

    warnings = [f"{f.file_name}: {w}" for f in facts.values() for w in f.warnings]
    warnings += [f"{f.file_name}: {f.read_error or f.agent_error}" for f in facts.values()
                 if f.read_error or f.agent_error]
    report = MatchingReport(
        documents=list(facts.values()),
        failed_documents=sorted(f.file_name for f in facts.values() if f.read_error or f.agent_error),
        code_links=len(code.links),
        ambiguous=len(items) + len(context_unresolved), resolved_by_agent=len(items) - len(unresolved),
        accounting_contexts=sum(len(b.accounting_contexts) for b in result.bundles),
        unresolved=unresolved + context_unresolved, warnings=warnings, llm_usd=round(usd_docs + usd_resolve, 6),
    )
    return result, report


def main(argv: list[str] | None = None) -> int:
    from ..intake import run_intake

    p = argparse.ArgumentParser(description="1번 매칭: 거래 ↔ 계약서·증빙")
    p.add_argument("--data-dir", required=True, help="원장·PDF가 있는 입력 폴더 (평가자 전용 폴더는 넣지 않는다)")
    p.add_argument("--no-cache", action="store_true", help="문서 해석 캐시를 쓰지 않음")
    args = p.parse_args(argv)

    data_dir = Path(args.data_dir).resolve()
    settings = load_settings()
    reset_budget()
    intake = run_intake(data_dir, settings["closing_date"].year)  # 0번 원장 정규화
    for issue in intake.issues:
        print(f"[0번 사람 검토] {issue}")
    result, report = run_matching(intake.txns, data_dir,
                                  cache_dir=None if args.no_cache else CACHE_DIR)

    name = data_dir.parent.name if data_dir.name == "INPUT" else data_dir.name
    out = PROJECT_ROOT / "outputs" / "matching" / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "matching_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    (out / "matching_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(json.dumps({"stats": result.stats, "bundles": result.bundle_stats, "ambiguous": report.ambiguous,
                      "resolved_by_agent": report.resolved_by_agent, "unresolved": len(report.unresolved),
                      "llm_usd": report.llm_usd, "output": str(out)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
