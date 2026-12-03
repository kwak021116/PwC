"""전체 흐름을 하나의 LangGraph로 잇는다 (docs/architecture.md의 그림과 같은 노드).

    normalize → match → review → handoff ─┬─ opinion (Case마다 병렬, 서브그래프) ─┬─ hitl → save
                                          └───────────────────────────────────────┘

- handoff가 검토 단위마다 저장만 / 사람 검토 / 의견 생성으로 나눈다 (`handoff.route`, 임시 규칙).
- opinion은 의견 생성 서브에이전트(3번 → RAG → 4번 서브그래프, `opinion.py`)다.
- hitl은 사람 검토 목록이 있으면 interrupt로 멈춘다. 재개 값은 {항목 id: 결정}.
"""

from __future__ import annotations

import json
import operator
import os
import uuid
from collections import Counter
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from llm_runtime import crewai_spent, reset_budget, reset_crewai_spent, spent_usd

from ..config import PROJECT_ROOT, load_settings
from ..contract_review.run import ContractReviewReport, run_contract_review
from ..contract_review_schema import ContractReviewResult
from ..document_reader import read_pdf
from ..intake import IntakeResult, run_intake
from ..matching.run import MatchingReport, run_matching
from ..matching_schema import MatchingResult
from ..schema import Transaction
from . import rag
from .handoff import HOLD, route
from .opinion import build_opinion_graph


class State(TypedDict, total=False):
    data_dir: str  # 0~4번이 원장·계약서·증빙을 읽는 입력 폴더
    out_dir: str  # save에서 단계별 결과와 검토 내역을 저장하는 폴더
    run_id: str  # 인계 패키지와 저장 결과에 붙이는 실행 식별자
    closing: date  # 2번 검토와 인계 패키지에 쓰는 결산 기준일
    opinion: bool  # False면 의견 생성(3·4번)을 부르지 않고 입력(ReviewPackage)만 만든다
    intake: IntakeResult  # 0번 정규화 결과·대사 내역; 불일치는 사람 검토로
    txns: list[Transaction]  # 0번이 만든 거래 목록; 1·2번 검토와 인계에 사용
    matching: MatchingResult  # 1번 매칭 결과; 2번 검토와 사람 검토 목록 구성에 사용
    matching_report: MatchingReport  # 1번 미해결 항목·처리 기록; 사람 검토와 요약 저장에 사용
    review: ContractReviewResult  # 2번 판정·근거·계산 결과; 인계와 사람 검토에 사용
    review_report: ContractReviewReport  # 2번 검토 건수·검증 기록·비용·소요시간; 결과 저장용
    packages: list[dict]  # handoff가 만든 Case별 ReviewPackage(JSON); 3·4번 입력
    human: list[dict]  # handoff가 2번 결과에서 바로 사람 검토로 분류한 항목
    closed: list[dict]  # handoff가 모두 적정으로 분류한 검토 단위; 저장·집계용
    agent_results: Annotated[list[dict], operator.add]  # Case별 3·4번 결과를 누적; 사람 검토 분류·저장에 사용
    notes: dict[str, dict]  # handoff가 만든 사람 검토 항목별 검토의견·후속조치 (graph/notes.py)
    queue: list[dict]  # hitl에서 모은 사람 검토 목록; 검토 대기·저장에 사용
    decisions: dict[str, Any]  # hitl 재개 시 받은 항목별 사람 결정; hitl.json에 저장


# ── 0·1·2번 ───────────────────────────────────────────────────────────
def normalize_node(s: State) -> State:
    reset_budget()
    reset_crewai_spent()
    rag.reset_spent()
    closing = load_settings()["closing_date"]
    intake = run_intake(Path(s["data_dir"]), closing.year)
    return {"intake": intake, "txns": intake.txns, "closing": closing}


def match_node(s: State) -> State:
    matching, report = run_matching(s["txns"], Path(s["data_dir"]))
    return {"matching": matching, "matching_report": report}


def review_node(s: State) -> State:
    # 거래 0건 계약 묶음은 2번이 검토하지 않고, hitl에서 사람 검토로 간다 (review_queue)
    result, report = run_contract_review(s["txns"], s["matching"], Path(s["data_dir"]), s["closing"])
    return {"review": result, "review_report": report}


def handoff_node(s: State) -> State:
    data_dir = Path(s["data_dir"])

    @cache
    def pages(name: str) -> dict[int, str]:
        path = data_dir / name
        return {p.page: p.text for p in read_pdf(path).pages} if path.is_file() else {}

    routed = route(s["txns"], s["review"], s["closing"], lambda f, p: pages(f).get(p), s["run_id"])
    return {"packages": [p.model_dump(mode="json") for p in routed.packages], "human": routed.human,
            "closed": routed.closed, "notes": review_notes({**s, "human": routed.human})}


def _item_context(s: State, item: dict) -> tuple[list, list[Transaction]]:
    """사람 검토 항목의 판정(2번)과 거래."""
    unit = next((r for r in (s["review"].reviews if s.get("review") else [])
                 if r.review_id == item.get("review_id")), None)
    findings = [f for f in (unit.findings if unit else []) if f.status != "ok"]
    by_id = {t.txn_id: t for t in s.get("txns", [])}
    ids = item.get("txn_ids") or item.get("suggested_txn_ids") or ([item["txn_id"]] if item.get("txn_id") else [])
    return findings, [by_id[i] for i in ids if i in by_id]


def review_notes(s: State) -> dict[str, dict]:
    """의견 생성 전에 정해지는 사람 검토 항목(0·1·2번)의 검토의견·후속조치 문장. 코드 초안을 LLM이 한 번 다듬는다.
    hitl은 재개할 때 다시 실행되므로 여기서 만들어 상태에 둔다 (같은 호출을 두 번 하지 않게)."""
    from concurrent.futures import ThreadPoolExecutor

    from .notes import human_note, polish, polish_enabled

    jobs = []
    for item in _base_queue(s):
        findings, txns = _item_context(s, item)
        if draft := human_note(item, findings, txns):
            jobs.append((item, findings, txns, draft))
    if not polish_enabled():
        return {item["id"]: {"opinion": d[0], "action": d[1], "polished": False} for item, _, _, d in jobs}

    def one(job):
        item, findings, txns, draft = job
        opinion, action, why = polish(item, findings, txns, draft)
        return item["id"], {"opinion": opinion, "action": action, "polished": why is None, "fallback": why}

    with ThreadPoolExecutor(8) as pool:
        return dict(pool.map(one, jobs))


# ── 의견 생성 서브에이전트 (3번 → RAG → 4번 서브그래프) ───────────────
def to_opinion(s: State) -> list[Send] | str:
    if not s.get("opinion") or not s.get("packages"):
        return "hitl"
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env", override=True)
    os.environ["ATECH_RUN_SOURCE_DIR"] = str(Path(s["data_dir"]).resolve())  # 4번은 원본 PDF를 이 폴더에서 다시 연다
    return [Send("opinion", {"package": p}) for p in s["packages"]]


# ── 사람 검토와 저장 ──────────────────────────────────────────────────
def review_queue(s: State) -> list[dict]:
    """사람 검토 목록: 0번 대사 불일치, 1번 미해결·안 이어진 문서·자료요청·빈 계약, 2번이 넘긴 것·묶음마다 다른 판정,
    의견 생성 미통과. 0·1·2번 항목에는 handoff에서 만든 검토의견·후속조치 문장(note)을 붙인다."""
    notes = s.get("notes") or {}
    q = [{**item, "note": notes[item["id"]]} if item["id"] in notes else item for item in _base_queue(s)]
    for r in s.get("agent_results", []):
        if r.get("processing_state") != "Completed":
            reason = r.get("error") or "; ".join(r.get("control_review", {}).get("rework_requests", [])[:3]) \
                or r.get("accounting_review", {}).get("action", "")
            q.append({"id": r["case_id"], "node": f"의견 생성 ({r.get('processing_state')})", "reason": reason})
    if not s.get("opinion"):
        q += [{"id": p["case"]["case_id"], "node": "의견 생성 미실행", "reason": p["case"]["perspective"]}
              for p in s.get("packages", [])]
    return q


def _base_queue(s: State) -> list[dict]:
    """의견 생성 결과와 관계없이 정해지는 사람 검토 항목 (0번·1번·2번)."""
    q: list[dict] = [{"id": f"0번-{i}", "node": "0번", "reason": x} for i, x in enumerate(s["intake"].issues, 1)]
    m, mr = s["matching"], s["matching_report"]
    # 문서 행·AI 검색 결과도 넘긴다 (화면의 검토의견·후속조치 문장에 쓴다: graph/notes.py)
    covered = _covered_contracts(s)
    q += [{"id": f"1번-미해결-{i}", "node": "1번", "file": u["file_name"], "reason": u["reason"],
           "suggested_txn_ids": u.get("suggested_txn_ids", []), "line": u.get("line"),
           "agent_reason": u.get("agent_reason")} for i, u in enumerate(mr.unresolved, 1)
          if not _contracts_of(m, u) & covered]
    q += [{"id": f"1번-문서-{d.file_name}", "node": "1번", "file": d.file_name,
           "reason": "어느 거래에도 안 이어진 문서"} for d in m.unlinked_documents]
    if m.data_requests:
        q.append({"id": "1번-자료요청", "node": "1번", "state": HOLD,
                  "reason": f"계약서·증빙이 없는 거래 {len(m.data_requests)}건",
                  "txn_ids": [r.txn_id for r in m.data_requests]})
    # 같은 계약서가 이미 1번 미해결(연결 후보 포함)로 올라갔으면 "빈 계약"으로 한 번 더 올리지 않는다
    unresolved_files = {u["file_name"] for u in mr.unresolved}
    q += [{"id": f"1번-빈계약-{b.contract_no}", "node": "1번", "reason": "거래 0건 계약 (매칭 실패 또는 미계상 의심)",
           "files": [d.file_name for d in b.contract_documents]} for b in m.bundles
          if not b.transactions and not any(d.file_name in unresolved_files for d in b.contract_documents)]
    seen: Counter[str] = Counter()
    for h in s.get("human", []):  # 한 검토 단위가 자료요청·판단 필요로 함께 넘어오면 항목을 나눈다
        seen[h["review_id"]] += 1
        n = seen[h["review_id"]]
        q.append({"id": h["review_id"] + (f" ({n})" if n > 1 else ""), "node": "2번", **h})
    conflicts = s["review"].conflicts if s.get("review") else []
    q += [{"id": f"2번-판정다름-{c['txn_id']}-{c['assertion']}", "node": "2번",
           "reason": "여러 계약 묶음에 든 거래의 판정이 묶음마다 다름", **c} for c in conflicts]
    return q


def _contracts_of(m: MatchingResult, u: dict) -> set[str]:
    """1번 미해결 항목이 속한 계약: 문서 행에 적힌 계약번호와, 그 문서가 들어 있는 묶음."""
    line = u.get("line") or {}
    names = {b.contract_no for b in m.bundles
             if any(d.file_name == u["file_name"]
                    for d in [*b.contract_documents, *b.evidence_documents, *b.other_documents])}
    return names | ({line["contract_no"]} if line.get("contract_no") else set())


def _covered_contracts(s: State) -> set[str]:
    """2번이 이미 회계사에게 넘긴 계약 (조정 후보 Case나 2번 사람 검토 항목의 거래가 든 묶음).
    이런 계약의 1번 미해결 문서 행은 따로 띄우지 않는다: 문서는 그 묶음에 이미 들어 있고,
    회계사는 그 계약 사례에서 함께 본다 (세트 B 솔담운영: 1번 "원장에 대응 거래 없음"과 2번 누락 판정이 같은 건)."""
    txns = {t for p in s.get("packages", []) for t in p["case"].get("txn_ids", [])}
    txns |= {t for h in s.get("human", []) for t in h.get("txn_ids", [])}
    return {b.contract_no for b in s["matching"].bundles if txns & set(b.txn_ids)}


def hitl_node(s: State) -> State:
    queue = review_queue(s)
    decisions = interrupt({"queue": queue}) if queue else {}
    return {"queue": queue, "decisions": decisions or {}}


def save_node(s: State) -> State:
    out = Path(s["out_dir"])
    (out / "packages").mkdir(parents=True, exist_ok=True)
    (out / "agent_reviews").mkdir(exist_ok=True)

    def dump(name: str, value: Any) -> None:
        text = value.model_dump_json(indent=2) if hasattr(value, "model_dump_json") else \
            json.dumps(value, ensure_ascii=False, indent=2, default=str)
        (out / name).write_text(text, encoding="utf-8")

    dump("0_intake.json", s["intake"])
    dump("1_matching_result.json", s["matching"])
    dump("1_matching_report.json", s["matching_report"])
    dump("2_contract_review_result.json", s["review"])
    dump("2_contract_review_report.json", s["review_report"])
    for p in s.get("packages", []):
        dump(f"packages/{p['case']['case_id']}.json", p)
    for r in s.get("agent_results", []):
        dump(f"agent_reviews/{r['case_id']}.json", r)
    dump("hitl.json", {"queue": s.get("queue", []), "decisions": s.get("decisions", {})})
    intake = s["intake"]
    summary = {
        "run_id": s["run_id"], "data_dir": s["data_dir"], "transactions": len(s["txns"]),
        "0_intake": {"reconciliation": {"맞음": sum(c.passed is True for c in intake.reconciliation),
                                        "불일치": sum(c.passed is False for c in intake.reconciliation),
                                        "대사 불가": sum(c.passed is None for c in intake.reconciliation)},
                     "issues": len(intake.issues)},
        "1_matching": {**s["matching"].stats, **s["matching"].bundle_stats,
                       "사람 검토 항목": len(s["matching_report"].unresolved)},
        "2_review": s["review"].stats,
        "handoff": {"저장만 (모두 적정)": len(s.get("closed", [])), "사람 검토 (2번에서 바로)": len(s.get("human", [])),
                    "의견 생성 Case": len(s.get("packages", []))},
        "opinion": {state: sum(r.get("processing_state") == state for r in s.get("agent_results", []))
                    for state in ("Completed", "WaitingHuman", "Rework", "Failed")} if s.get("opinion") else None,
        "hitl_queue": len(s.get("queue", [])),
        "llm_usd": round(spent_usd() - rag.spent()["judge_usd"], 6),  # 0·1·2번 (ask_json, RAG 판정 제외)
        "opinion_llm": crewai_spent() if s.get("opinion") else None,  # 3·4번 (CrewAI 이벤트의 토큰 사용량)
        "rag_llm": rag.spent() if s.get("opinion") else None,  # RAG 임베딩 + 판정
    }
    dump("summary.json", summary)
    return {}


# 체크포인트에 저장되는 우리 타입. 등록하지 않으면 재개할 때 읽기가 막힌다 (LangGraph가 곧 기본으로 막음)
STATE_TYPES = [IntakeResult, Transaction, MatchingResult, MatchingReport, ContractReviewResult, ContractReviewReport]


def serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=[(t.__module__, t.__name__) for t in STATE_TYPES])


def build_graph(checkpointer: Any = None):
    g = StateGraph(State)
    for name, fn in [("normalize", normalize_node), ("match", match_node),
                     ("review", review_node), ("handoff", handoff_node), ("opinion", build_opinion_graph()),
                     ("hitl", hitl_node), ("save", save_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "normalize")
    g.add_edge("normalize", "match")
    g.add_edge("match", "review")
    g.add_edge("review", "handoff")
    g.add_conditional_edges("handoff", to_opinion, ["opinion", "hitl"])  # Q1: 의견 생성이 켜져 있고 Case가 있으면 실행, 아니면 사람 검토 단계로
    g.add_edge("opinion", "hitl")
    g.add_edge("hitl", "save")
    g.add_edge("save", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver(serde=serializer()))


def initial_state(data_dir: Path, opinion: bool, out_root: Path | None = None) -> State:
    name = data_dir.parent.name if data_dir.name == "INPUT" else data_dir.name
    # 같은 초에 여러 실행을 띄워도 결과 폴더가 겹치지 않게 짧은 무작위 꼬리를 붙인다
    run_id = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}_{name}"
    out = (out_root or PROJECT_ROOT / "outputs" / "graph") / run_id
    return {"data_dir": str(data_dir), "out_dir": str(out), "run_id": run_id, "opinion": opinion,
            "agent_results": []}
