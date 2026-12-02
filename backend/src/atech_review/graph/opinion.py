"""의견 생성 서브에이전트: Case 하나에 대한 서브그래프 (docs/architecture.md의 CrewAI 서브그래프).

    write (3번) → retrieve (RAG) → check (4번) ─┬─ 통과 → finish
         ↑                                      ├─ 수정 요청, 횟수 남음 → write (1회)
         └──────────────────────────────────────┘  수정 요청, 횟수 끝 → finish

- write·check는 CrewAI 3·4번(changhoon_review.crew)을 부른다. 재작성 피드백을 넘기려고 3번에 previous·control 인자를 더했다.
- retrieve는 RAG 자리다. 지금은 빈 결과를 돌려준다.
- 4번이 수정을 요청하면 3번은 이전 초안과 4번 지적(rework_requests, 통과 못 한 checks)을 받아 다시 쓴다.
  상한(MAX_REVISIONS)은 1회. 자료가 부족한 Case는 3번이 LLM 없이 같은 보류 초안을 내므로 다시 쓰지 않는다.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

MAX_REVISIONS = 1  # 4번 → 3번 재작성 최대 횟수


class OpinionState(TypedDict, total=False):
    package: dict  # ReviewPackage (json)
    draft: Any  # 3번 의견 초안 (AccountingReviewDraft)
    references: list[dict]  # RAG 검색 결과 (자리만)
    control: Any  # 4번 검수 결과 (ControlReviewResult)
    revisions: int  # 4번 → 3번 수정 횟수
    error: str
    agent_results: Annotated[list[dict], operator.add]  # 부모 그래프로 올라가는 Case 결과


def _package(s: OpinionState):
    from changhoon_review.models import ReviewPackage

    return ReviewPackage.model_validate(s["package"])


def write_node(s: OpinionState) -> OpinionState:
    """3번 · 회계 의견 작성."""
    from changhoon_review.crew import run_accounting_review

    if s.get("draft") is None:
        kwargs, again = {}, {}
    else:  # 4번 수정 요청으로 다시 씀: 이전 초안과 4번 지적을 넘긴다
        kwargs, again = {"previous": s["draft"], "control": s["control"]}, {"revisions": s.get("revisions", 0) + 1}
    try:
        return {"draft": run_accounting_review(_package(s), **kwargs), **again}
    except Exception as exc:  # noqa: BLE001 — 한 Case가 실패해도 나머지는 계속, 실패한 Case는 사람에게
        return {"error": f"3번 실패 ({type(exc).__name__})"}


def retrieve_node(s: OpinionState) -> OpinionState:
    """RAG · 감사 기준·공개 사례 검색. 자리만 있다 (4번에 넘기는 방법은 RAG를 붙일 때 정한다)."""
    return {"references": []}


def check_node(s: OpinionState) -> OpinionState:
    """4번 · 통제 검수."""
    from changhoon_review.crew import run_control_review

    try:
        return {"control": run_control_review(_package(s), s["draft"])}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"4번 실패 ({type(exc).__name__})"}


def after_write(s: OpinionState) -> str:
    return "finish" if s.get("error") else "retrieve"


def after_check(s: OpinionState) -> str:
    if s.get("error") or s["control"].disposition == "Pass":
        return "finish"
    if _package(s).evidence_review.status != "Sufficient":  # 3번이 같은 보류 초안을 낼 뿐이라 다시 쓰지 않는다
        return "finish"
    return "write" if s.get("revisions", 0) < MAX_REVISIONS else "finish"


def finish_node(s: OpinionState) -> OpinionState:
    """3·4번 결과를 Case 결과로 묶는다. 상태 규칙은 팀원의 run_review_package와 같다."""
    from changhoon_review.models import AgentReviewResponse

    package = _package(s)
    if s.get("error"):
        return {"agent_results": [{"case_id": package.case.case_id, "processing_state": "Failed",
                                   "error": s["error"]}]}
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
    return {"agent_results": [{**result.model_dump(mode="json"), "revisions": s.get("revisions", 0)}]}


def build_opinion_graph():
    g = StateGraph(OpinionState)
    for name, fn in [("write", write_node), ("retrieve", retrieve_node), ("check", check_node),
                     ("finish", finish_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "write")
    g.add_conditional_edges("write", after_write, ["retrieve", "finish"])  # Q2: 초안 작성 성공 시 검색 단계로, 오류 시 실패 결과 정리
    g.add_edge("retrieve", "check")
    g.add_conditional_edges("check", after_check, ["finish", "write"])  # Q3: 오류 없이 검수 미통과·자료 충분·보완 횟수 남으면 재작성, 아니면 결과 정리
    g.add_edge("finish", END)
    return g.compile()
