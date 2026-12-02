"""의견 생성 서브에이전트: Case 하나에 대한 서브그래프 (docs/architecture.md의 CrewAI 서브그래프).

    write (3번) → retrieve (RAG) → check (4번) ─┬─ 통과·기준 피드백 없음 → finish
         ↑                                      ├─ 수정 요청 또는 기준 피드백, 횟수 남음 → write
         └──────────────────────────────────────┘  횟수 끝·새로 찾은 조항 없음 → finish

- write·check는 CrewAI 3·4번(changhoon_review.crew)을 부른다.
- retrieve는 2번 판정·계약 조건으로 K-IFRS 조항·공개 사례를 찾아 references에 담는다(graph/rag.py).
- check(4번)는 references에 비추어 의견을 검수하고 기준 피드백(standards_feedback)을 쓴다.
- 4번이 수정을 요청하거나 기준 피드백을 쓰면 write(3번)가 직전 초안·피드백·references를 받아 다시 쓴다.
  상한(MAX_REVISIONS)은 2회. 자료 부족으로 보류한 의견(Pending)은 다시 써도 같으므로 다시 쓰지 않는다.
- 기준 피드백이 인용한 조항(K-IFRS 제○호 문단 ○)이 references에 없으면 check에서 번호로 찾아 더한다(rag.lookup).
  조항 DB에도 없으면 근거 없는 피드백이라 버린다.
- 사례 ID("사례 ADDITIONAL-…")로 인용한 피드백은 references에 있는 사례일 때만 남긴다.
- 근거 꼬리표(조항 번호·사례 ID)가 없는 피드백은 3번에게 넘기지만 다시 쓰는 신호로는 쓰지 않는다.
- 다시 쓴 뒤(2회차부터)에는 4번이 references에 없던 조항을 짚어 번호로 새로 찾아온 경우에만 한 번 더 쓴다.
  처음부터 references에 있던 조항·사례는 3번이 이미 받은 자료라, 새로 짚었어도 다시 쓰는 이유가 되지 않는다
  (그때 부족한 것은 글이 아니라 거래 자료다).
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

MAX_REVISIONS = 2  # 4번 → 3번 수정 요청 최대 횟수


class OpinionState(TypedDict, total=False):
    package: dict  # ReviewPackage (json)
    draft: Any  # 3번 의견 초안 (AccountingReviewDraft)
    references: list[dict]  # RAG 검색 결과 (조항·사례·요약)
    control: Any  # 4번 검수 결과 (ControlReviewResult)
    revisions: int  # 4번 → 3번 수정 횟수
    history: Annotated[list[dict], operator.add]  # 회차별 3번 초안·4번 결과 (다시 쓰기 효과 비교용)
    error: str
    agent_results: Annotated[list[dict], operator.add]  # 부모 그래프로 올라가는 Case 결과


def _package(s: OpinionState):
    from changhoon_review.models import ReviewPackage

    return ReviewPackage.model_validate(s["package"])


def write_node(s: OpinionState) -> OpinionState:
    """3번 · 회계 의견 작성. 4번 피드백으로 다시 쓸 때는 직전 초안·4번 결과·RAG 결과를 함께 넘긴다."""
    from changhoon_review.crew import run_accounting_review

    if s.get("draft") is None:
        revision, again = None, {}
    else:
        revision = {"draft": s["draft"], "control": s.get("control"), "references": s.get("references")}
        again = {"revisions": s.get("revisions", 0) + 1}
    try:
        return {"draft": run_accounting_review(_package(s), revision=revision), **again}
    except Exception as exc:  # noqa: BLE001 — 한 Case가 실패해도 나머지는 계속, 실패한 Case는 사람에게
        return {"error": f"3번 실패 ({type(exc).__name__})"}


def retrieve_node(s: OpinionState) -> OpinionState:
    """RAG · 감사 기준·공개 사례 검색. 실패해도 계속한다(이유는 references의 summary에)."""
    from atech_review.graph import rag

    if s.get("references"):  # 조항 쿼리는 패키지로만 만들어 같은 후보가 나온다. 4번이 인용한 조항은 check에서 더한다
        return {}
    return {"references": rag.retrieve(s["package"], s.get("draft"))}


def check_node(s: OpinionState) -> OpinionState:
    """4번 · 통제 검수."""
    from changhoon_review.crew import run_control_review

    try:
        control = run_control_review(_package(s), s["draft"], references=s.get("references"))
    except Exception as exc:  # noqa: BLE001
        return {"error": f"4번 실패 ({type(exc).__name__})"}
    refs, fetched, keys, dropped, uncited = _cited_clauses(s, control)
    draft = s["draft"]
    entry = {"round": s.get("revisions", 0),
             "draft": {k: getattr(draft, k, None) for k in ("status", "issue", "opinion", "evidence", "action")},
             "control": {k: getattr(control, k, None) for k in ("disposition", "rework_requests", "standards_feedback")},
             "feedback_clauses": keys, "fetched": [f"{r['기준서']}:{r['문단범위']}" for r in fetched],
             "dropped_feedback": dropped, "uncited_feedback": uncited}
    return {"control": control, "references": refs, "history": [entry]}


def _cited_clauses(s: OpinionState, control) -> tuple[list[dict], list[dict], list[str], list[str], list[str]]:
    """기준 피드백의 근거 꼬리표(조항 번호·사례 ID)를 references와 맞춘다.
    → (references, 새로 찾은 조항, 지적한 근거 키, 버린 피드백, 꼬리표 없는 피드백).
    - 조항: references에 없으면 번호로 찾아 더한다. 사례: 4번이 볼 수 있는 사례는 이미 references에 있으므로 찾지 않는다.
    - 인용한 근거가 references에도 조항 DB에도 없으면 근거 없는 피드백이라 control에서 뺀다.
    - 꼬리표가 없으면 3번에게는 그대로 넘기되, 근거 키를 만들 수 없어 다시 쓰는 신호로는 쓰지 않는다."""
    from atech_review.graph import rag

    refs = list(s.get("references") or [])
    case_ids = {r.get("id") for r in refs if r.get("type") == "case"}
    feedback = list(getattr(control, "standards_feedback", None) or [])
    fetched, keys, kept, dropped, uncited = [], [], [], [], []
    for f in feedback:
        cites, cases = rag.cited(f), rag.cited_cases(f)
        if not cites and not cases:
            kept.append(f)
            uncited.append(f)
            continue
        clauses = lambda: [r for r in refs if r.get("type") == "clause"]  # noqa: E731
        missing = [c for c in cites if not any(rag.covers(r, c) for r in clauses())]
        if missing and rag.enabled():
            try:
                new = rag.lookup(missing)
            except Exception:  # noqa: BLE001 — 조회 실패(벡터DB 없음 등)면 피드백을 버리지 않고 그대로 쓴다
                new = None
            if new is None:
                kept.append(f)
                keys.append(f)
                continue
            new = [r for r in new if rag._clause_id(r) not in {rag._clause_id(x) for x in clauses()}]
            refs += new
            fetched += new
        hit = [rag._clause_id(r) for r in clauses() if any(rag.covers(r, c) for c in cites)]
        hit += [c for c in cases if c in case_ids]
        if not hit and rag.enabled():  # 인용한 조항·사례가 검색 결과에도 DB에도 없다
            dropped.append(f)
            continue
        kept.append(f)
        keys += hit or [f]
    if dropped:
        control.standards_feedback = kept
    return refs, fetched, sorted(set(keys)), dropped, uncited


def after_write(s: OpinionState) -> str:
    return "finish" if s.get("error") else "retrieve"


def after_check(s: OpinionState) -> str:
    control = s.get("control")
    if s.get("error") or s.get("revisions", 0) >= MAX_REVISIONS or getattr(s.get("draft"), "status", None) == "Pending":
        return "finish"
    if control.disposition != "Pass":
        return "write"
    hist = s.get("history") or []
    if not hist or not hist[-1]["feedback_clauses"]:  # 근거 꼬리표가 있는 기준 피드백이 없다
        return "finish"
    if len(hist) >= 2 and not hist[-1]["fetched"]:
        return "finish"  # 2회차부터는 새로 찾아온 조항이 있을 때만: 이미 받은 자료로는 더 써도 같다
    return "write"


def finish_node(s: OpinionState) -> OpinionState:
    """3·4번 결과를 Case 결과로 묶는다. 상태 규칙은 팀원의 run_review_package와 같다."""
    from changhoon_review.models import AgentReviewResponse

    package = _package(s)
    if s.get("error"):
        return {"agent_results": [{"case_id": package.case.case_id, "processing_state": "Failed",
                                   "error": s["error"], "references": s.get("references", []),
                                   "history": s.get("history", [])}]}
    draft, control = s["draft"], s["control"]
    if control.disposition != "Pass":
        decision, state, allowed = "Awaiting", "Rework", ["AddEvidence", "CreateRequest"]
    elif draft.status == "Closed":
        decision, state, allowed = "NotRequired", "Completed", []
    elif draft.status == "Pending":  # 보류 의견은 승인할 수 없고 자료를 더하거나 요청만 한다
        decision, state, allowed = "Awaiting", "WaitingHuman", ["AddEvidence", "CreateRequest"]
    else:
        decision, state, allowed = "Awaiting", "WaitingHuman", ["Approve", "Reject", "AddEvidence", "CreateRequest"]
    result = AgentReviewResponse(
        run_id=package.run_id, case_id=package.case.case_id, case_version=package.case_version, case=package.case,
        accounting_review=draft, control_review=control, human_decision=decision, processing_state=state,
        allowed_actions=allowed)
    return {"agent_results": [{**result.model_dump(mode="json"), "revisions": s.get("revisions", 0),
                               "references": s.get("references", []), "history": s.get("history", [])}]}


def build_opinion_graph():
    g = StateGraph(OpinionState)
    for name, fn in [("write", write_node), ("retrieve", retrieve_node), ("check", check_node),
                     ("finish", finish_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "write")
    g.add_conditional_edges("write", after_write, ["retrieve", "finish"])
    g.add_edge("retrieve", "check")
    g.add_conditional_edges("check", after_check, ["finish", "write"])
    g.add_edge("finish", END)
    return g.compile()
