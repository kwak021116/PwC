"""전체 흐름을 하나의 LangGraph로 잇는다 (docs/architecture.md의 그림과 같은 노드).

    normalize ─┬─ match ─┬─ review → handoff ─┬─ opinion (Case마다 병렬, 서브그래프) ─┬─ hitl → save
               └─ read  ─┘                     └───────────────────────────────────────┘

- read는 2번 문서 읽기를 매칭과 동시에 미리 해 캐시에 올린다 (review는 캐시를 쓴다).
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

from llm_runtime import ask_json, crewai_spent, reset_budget, reset_crewai_spent, spent_usd

from ..config import PROJECT_ROOT, load_settings
from ..contract_review.reading import CACHE_DIR, read_documents
from ..contract_review.run import ContractReviewReport, review_mode, run_contract_review
from ..contract_review_schema import ContractReviewResult
from ..document_reader import read_pdf
from ..intake import IntakeResult, run_intake
from ..matching.run import MatchingReport, run_matching
from ..matching_schema import MatchingResult
from ..schema import Transaction
from .handoff import HOLD, route
from .opinion import build_opinion_graph


class State(TypedDict, total=False):
    data_dir: str
    out_dir: str
    run_id: str
    closing: date
    opinion: bool  # False면 의견 생성(3·4번)을 부르지 않고 입력(ReviewPackage)만 만든다
    intake: IntakeResult
    txns: list[Transaction]
    prefetch_usd: float
    matching: MatchingResult
    matching_report: MatchingReport
    review: ContractReviewResult
    review_report: ContractReviewReport
    packages: list[dict]  # ReviewPackage (json)
    human: list[dict]  # 2번에서 바로 사람 검토로
    closed: list[dict]  # 모두 적정 (저장만)
    agent_results: Annotated[list[dict], operator.add]  # 의견 생성 Case 결과 (서브그래프가 모아 넣음)
    queue: list[dict]  # 사람 검토 목록
    decisions: dict[str, Any]


# ── 0·1·2번 ───────────────────────────────────────────────────────────
def normalize_node(s: State) -> State:
    reset_budget()
    reset_crewai_spent()
    closing = load_settings()["closing_date"]
    intake = run_intake(Path(s["data_dir"]), closing.year)
    return {"intake": intake, "txns": intake.txns, "closing": closing}


def read_node(s: State) -> State:
    """2번 문서 읽기는 매칭 결과와 무관하므로 매칭과 동시에 해 둔다 (묶음 판단 모드는 읽기 단계가 없다)."""
    if review_mode() == "agent":
        return {"prefetch_usd": 0.0}
    _, _, usd = read_documents(Path(s["data_dir"]), None, ask_json, CACHE_DIR)
    return {"prefetch_usd": usd}


def match_node(s: State) -> State:
    matching, report = run_matching(s["txns"], Path(s["data_dir"]))
    return {"matching": matching, "matching_report": report}


def review_node(s: State) -> State:
    # 거래 0건 계약 묶음은 2번이 검토하지 않고, hitl에서 사람 검토로 간다 (review_queue)
    result, report = run_contract_review(s["txns"], s["matching"], Path(s["data_dir"]), s["closing"],
                                         cache_dir=CACHE_DIR)
    report.llm_usd = round(report.llm_usd + s.get("prefetch_usd", 0.0), 6)
    return {"review": result, "review_report": report}


def handoff_node(s: State) -> State:
    data_dir = Path(s["data_dir"])

    @cache
    def pages(name: str) -> dict[int, str]:
        path = data_dir / name
        return {p.page: p.text for p in read_pdf(path).pages} if path.is_file() else {}

    routed = route(s["txns"], s["review"], s["closing"], lambda f, p: pages(f).get(p), s["run_id"])
    return {"packages": [p.model_dump(mode="json") for p in routed.packages], "human": routed.human,
            "closed": routed.closed}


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
    의견 생성 미통과."""
    q: list[dict] = [{"id": f"0번-{i}", "node": "0번", "reason": x} for i, x in enumerate(s["intake"].issues, 1)]
    m, mr = s["matching"], s["matching_report"]
    q += [{"id": f"1번-미해결-{i}", "node": "1번", "file": u["file_name"], "reason": u["reason"],
           "suggested_txn_ids": u.get("suggested_txn_ids", [])} for i, u in enumerate(mr.unresolved, 1)]
    q += [{"id": f"1번-문서-{d.file_name}", "node": "1번", "file": d.file_name,
           "reason": "어느 거래에도 안 이어진 문서"} for d in m.unlinked_documents]
    if m.data_requests:
        q.append({"id": "1번-자료요청", "node": "1번", "state": HOLD,
                  "reason": f"계약서·증빙이 없는 거래 {len(m.data_requests)}건",
                  "txn_ids": [r.txn_id for r in m.data_requests]})
    q += [{"id": f"1번-빈계약-{b.contract_no}", "node": "1번", "reason": "거래 0건 계약 (매칭 실패 또는 미계상 의심)",
           "files": [d.file_name for d in b.contract_documents]} for b in m.bundles if not b.transactions]
    seen: Counter[str] = Counter()
    for h in s.get("human", []):  # 한 검토 단위가 자료요청·판단 필요로 함께 넘어오면 항목을 나눈다
        seen[h["review_id"]] += 1
        n = seen[h["review_id"]]
        q.append({"id": h["review_id"] + (f" ({n})" if n > 1 else ""), "node": "2번", **h})
    conflicts = s["review"].conflicts if s.get("review") else []
    q += [{"id": f"2번-판정다름-{c['txn_id']}-{c['assertion']}", "node": "2번",
           "reason": "여러 계약 묶음에 든 거래의 판정이 묶음마다 다름", **c} for c in conflicts]
    for r in s.get("agent_results", []):
        if r.get("processing_state") != "Completed":
            reason = r.get("error") or "; ".join(r.get("control_review", {}).get("rework_requests", [])[:3]) \
                or r.get("accounting_review", {}).get("action", "")
            q.append({"id": r["case_id"], "node": f"의견 생성 ({r.get('processing_state')})", "reason": reason})
    if not s.get("opinion"):
        q += [{"id": p["case"]["case_id"], "node": "의견 생성 미실행", "reason": p["case"]["perspective"]}
              for p in s.get("packages", [])]
    return q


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
        "llm_usd": round(spent_usd(), 6),  # 0·1·2번 (ask_json)
        "opinion_llm": crewai_spent() if s.get("opinion") else None,  # 3·4번 (CrewAI 이벤트의 토큰 사용량)
    }
    dump("summary.json", summary)
    return {}


# 체크포인트에 저장되는 우리 타입. 등록하지 않으면 재개할 때 읽기가 막힌다 (LangGraph가 곧 기본으로 막음)
STATE_TYPES = [IntakeResult, Transaction, MatchingResult, MatchingReport, ContractReviewResult, ContractReviewReport]


def serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=[(t.__module__, t.__name__) for t in STATE_TYPES])


def build_graph(checkpointer: Any = None):
    g = StateGraph(State)
    for name, fn in [("normalize", normalize_node), ("read", read_node), ("match", match_node),
                     ("review", review_node), ("handoff", handoff_node), ("opinion", build_opinion_graph()),
                     ("hitl", hitl_node), ("save", save_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "normalize")
    g.add_edge("normalize", "read")
    g.add_edge("normalize", "match")
    g.add_edge(["read", "match"], "review")
    g.add_edge("review", "handoff")
    g.add_conditional_edges("handoff", to_opinion, ["opinion", "hitl"])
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
