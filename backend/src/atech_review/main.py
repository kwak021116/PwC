"""To-Be 1(자료 정규화) → 2(Screening) 실행 진입점.

    uv run atech-review                    # 1·2 단계 모두 실행
    uv run atech-review --stage normalize  # 1 단계만 실행 (열 매핑이 사전으로 되면 LLM 미호출)
    uv run atech-review --stage population # 1 단계 + 2-1 분석적 절차 모집단까지 (LLM 미호출)
    uv run atech-review --data-dir <폴더>  # 다른 데이터셋으로 실행
    uv run atech-review --refresh          # 캐시가 있어도 다시 실행

같은 입력·설정·코드·모델로 이미 실행한 적이 있으면 cache/stage12/의 결과를 그대로 쓴다 (LLM 호출 0회, cache.py).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from . import cache
from .config import PROJECT_ROOT, load_settings, load_yaml
from .facts import build_context
from .normalize import normalize


def _jsonable(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, list):
        return [o.model_dump(mode="json") if hasattr(o, "model_dump") else o for o in obj]
    return obj


def _write(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(_jsonable(obj), ensure_ascii=False, indent=2), encoding="utf-8")


def _run_cycle(data_dir: Path, run_dir: Path, run_id: str, settings: dict[str, Any], parts: dict[str, str],
               key: str, log: dict[str, Any]) -> int:
    """To-Be 1·2를 LangGraph(정규화 노드 → 거래순환 Screening 노드)로 실행한다."""
    from .column_mapping import make_ai_mapper
    from .normalize import NormalizationError
    from .stage12_graph import build_stage12_graph

    t0 = time.perf_counter()
    mapping_usage: dict[str, int] = {}
    graph = build_stage12_graph(mapper=make_ai_mapper(settings["llm"], mapping_usage))
    state = graph.invoke({"data_dir": data_dir, "files": settings["files"], "closing_date": settings["closing_date"]})
    if state.get("error"):
        log["stages"]["normalization"] = {"error": state["error"]}
        _write(run_dir / "run_log.json", log)
        raise NormalizationError(state["error"])
    data, result, trace, usage = state["normalized"], state["screening"], state["trace"], state["usage"]
    ctx = build_context(data, settings["closing_date"])
    for name, obj in (("01_sales.json", data.sales), ("01_expenses.json", data.expenses),
                      ("01_financials.json", data.financials), ("01_reconciliation.json", data.reconciliation),
                      ("01_column_mappings.json", data.column_mappings), ("01_context.json", ctx),
                      ("02_screening_result.json", result)):
        _write(run_dir / name, obj)
    population = {"engine": "cycle", "units": trace["units"]}
    triage = {"engine": "cycle", "decisions": trace["decisions"], "llm_calls": trace["llm_calls"]}
    (run_dir / "02_population.json").write_text(json.dumps(population, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "02_triage.json").write_text(json.dumps(triage, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = cache.save(key, parts, {"01_normalized.json": _jsonable(data),
                                    "02_screening_result.json": _jsonable(result),
                                    "02_population.json": population, "02_triage.json": triage}, usage, run_id)
    seconds = round(time.perf_counter() - t0, 2)
    failed = [c.name for c in data.reconciliation if not c.passed]
    st = result.stats
    log["cache"] = {"hit": False, "key": key, "saved": str(saved)}
    log["stages"]["normalization"] = {"sales": len(data.sales), "expenses": len(data.expenses),
                                      "column_mapping": {m.file: m.method for m in data.column_mappings},
                                      "mapping_usage": mapping_usage, "reconciliation_failed": failed}
    log["stages"]["screening"] = {"engine": "cycle", "seconds": seconds, "usage": usage, **st}
    _write(run_dir / "run_log.json", log)
    maps = ", ".join(f"{m.ledger}:{'사전' if m.method == 'dictionary' else 'AI'}" for m in data.column_mappings)
    print(f"[1] 정규화 완료: 매출 {len(data.sales)}건 · 비용 {len(data.expenses)}건 · 열 매핑({maps}) · "
          f"대사 {len(data.reconciliation) - len(failed)}/{len(data.reconciliation)} 일치")
    for name in failed:
        print(f"    ! 대사 불일치: {name}")
    print(f"[2] 거래순환 Screening 완료: 판정 단위 {st['population_units']}개 → Case {st['cases']}건 "
          f"(거래처 {st['counterparties_with_cases']}/{st['total_counterparties']}곳 · "
          f"전표 {st['linked_transactions']}/{st['total_transactions']}건) · LLM 판정 {st['sent_to_ai']}건 · "
          f"제외 {st['pruned_by_ai']}건 · LLM {st['llm_calls']}회 · 입력 토큰 {usage['prompt_tokens']:,} · {seconds}초")
    print(f"    검토 깊이: 정밀 검토 {st['cases_full_review']}건 · 확인 목록 {st['cases_check_list']}건")
    for p in result.procedure_lists:
        in_case = sum(i.case_id is not None for i in p.items)
        print(f"    [절차 목록] {p.procedure_id} ({', '.join(p.reason_codes)}) 전표 {len(p.items)}건 · "
              f"거래처 {p.counterparties}곳 · {p.total_amount:,}원" + (f" · 이상 Case와 겹침 {in_case}건" if in_case else ""))
    for c in result.cases:
        depth = {"full": "정밀", "check": "확인"}.get(c.review_depth or "", "-")
        print(f"    - [{depth}·{c.review_priority}] {c.case_id} {c.counterparty_name} {len(c.txn_ids)}건 "
              f"{c.total_amount:,}원 · 사유 {', '.join(dict.fromkeys(r.code for r in c.reasons))}"
              + (" (판단 보류)" if c.judgment_failed else ""))
    print(f"결과: {run_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    settings = load_settings()

    ap = argparse.ArgumentParser(description="A테크 결산검토 To-Be 1·2")
    ap.add_argument("--data-dir", default=settings["data_dir"])
    ap.add_argument("--stage", choices=["normalize", "population", "screening"], default="screening")
    ap.add_argument("--verbose", action="store_true", help="CrewAI 실행 로그 출력")
    ap.add_argument("--refresh", action="store_true", help="캐시가 있어도 1·2단계를 다시 실행")
    ap.add_argument("--engine", choices=["cycle", "legacy"], default=settings["screening"].get("engine", "cycle"),
                    help="Screening 방식: cycle = 거래순환 LangGraph, legacy = 기존 CrewAI 가지치기")
    args = ap.parse_args(argv)

    data_dir = (PROJECT_ROOT / args.data_dir).resolve()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = PROJECT_ROOT / settings["output_dir"] / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    closing = settings["closing_date"]
    log: dict[str, Any] = {"run_id": run_id, "data_dir": str(data_dir), "stages": {}}

    # ── 캐시: 같은 입력·설정·코드·모델이면 저장된 1·2단계 결과를 쓴다 (LLM 호출 0회) ──
    parts = cache.key_parts(data_dir, settings["files"], args.engine)
    key = cache.cache_key(parts)
    if args.stage == "screening" and not args.refresh and (hit := cache.load(key)):
        for f in hit["dir"].glob("*.json"):
            (run_dir / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
        st = hit["result"].stats
        log["cache"] = {"hit": True, "key": key, "created": hit["manifest"]["created"]}
        _write(run_dir / "run_log.json", log)
        print(f"[캐시] {key} ({hit['manifest']['created']} 실행 결과) 사용 — LLM 호출 0회")
        print(f"[2] Case {st['cases']}건 (거래처 {st['counterparties_with_cases']}/{st['total_counterparties']}곳)")
        print(f"결과: {run_dir}")
        return 0

    if args.stage == "screening" and args.engine == "cycle":
        return _run_cycle(data_dir, run_dir, run_id, settings, parts, key, log)

    # ── To-Be 1: 자료 정규화 (Code, 열 이름을 모를 때만 AI 매핑 + Code 검증) ──
    from .column_mapping import make_ai_mapper

    t0 = time.perf_counter()
    mapping_usage: dict[str, int] = {}
    data = normalize(data_dir, settings["files"], closing.year, load_yaml("columns.yaml"),
                     mapper=make_ai_mapper(settings["llm"], mapping_usage))
    ctx = build_context(data, closing)
    _write(run_dir / "01_sales.json", data.sales)
    _write(run_dir / "01_expenses.json", data.expenses)
    _write(run_dir / "01_financials.json", data.financials)
    _write(run_dir / "01_reconciliation.json", data.reconciliation)
    _write(run_dir / "01_column_mappings.json", data.column_mappings)
    _write(run_dir / "01_context.json", ctx)
    failed = [c.name for c in data.reconciliation if not c.passed]
    log["stages"]["normalization"] = {
        "seconds": round(time.perf_counter() - t0, 2),
        "sales": len(data.sales),
        "expenses": len(data.expenses),
        "column_mapping": {m.file: m.method for m in data.column_mappings},
        "mapping_usage": mapping_usage,
        "reconciliation_failed": failed,
    }
    maps = ", ".join(f"{m.ledger}:{'사전' if m.method == 'dictionary' else 'AI'}" for m in data.column_mappings)
    print(f"[1] 정규화 완료: 매출 {len(data.sales)}건 · 비용 {len(data.expenses)}건 · 열 매핑({maps}) · "
          f"대사 {len(data.reconciliation) - len(failed)}/{len(data.reconciliation)} 일치")
    for name in failed:
        print(f"    ! 대사 불일치: {name}")

    # ── To-Be 2-1: 분석적 절차 모집단 (Code, LLM 호출 없음) ──
    if args.stage == "population":
        from .screening import run_population

        population = run_population(ctx, data, settings["screening"])
        _write(run_dir / "02_population.json", population)
        parties = {(i.ledger, i.counterparty_code) for i in population.items}
        print(f"[2-1] 모집단: {len(population.items)}개 단위(관점×거래처) · 거래처 {len(parties)}곳 · "
              f"전표 {len({t for i in population.items for t in i.txn_ids})}건")

    # ── To-Be 2: Screening (모집단 → AI 판정 → 검산) ──
    if args.stage == "screening":
        from .screening import run_screening

        t0 = time.perf_counter()
        result, population, records, usage = run_screening(
            ctx, data, settings["llm"], settings["screening"], args.verbose)
        _write(run_dir / "02_screening_result.json", result)  # ← 3단계(Evidence Review) 입력
        _write(run_dir / "02_population.json", population)
        _write(run_dir / "02_triage.json", records)
        saved = cache.save(key, parts, {"01_normalized.json": _jsonable(data),
                                        "02_screening_result.json": _jsonable(result),
                                        "02_population.json": _jsonable(population),
                                        "02_triage.json": _jsonable(records)}, usage, run_id)
        log["cache"] = {"hit": False, "key": key, "saved": str(saved)}
        seconds = round(time.perf_counter() - t0, 2)
        log["stages"]["screening"] = {"seconds": seconds, "usage": usage,
                                      **result.stats}
        st = result.stats
        print(f"[2] Screening 완료: 모집단 {st['population_units']}개 단위 → Case {st['cases']}건 "
              f"(거래처 {st['counterparties_with_cases']}/{st['total_counterparties']}곳 · "
              f"전표 {st['linked_transactions']}/{st['total_transactions']}건) · 판단 보류 {st['judgment_failed']}건 · "
              f"LLM {usage.get('successful_requests', 0)}회 · "
              f"입력 토큰 {usage.get('prompt_tokens', 0):,} · {seconds}초")
        for c in result.cases:
            print(f"    - [{c.review_priority}] {c.case_id} {c.counterparty_name} {len(c.txn_ids)}건 "
                  f"{c.total_amount:,}원" + (" (판단 보류)" if c.judgment_failed else ""))

    _write(run_dir / "run_log.json", log)
    print(f"결과: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
