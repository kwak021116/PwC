"""의견 생성 서브에이전트: Case 하나에 대한 서브그래프 (docs/architecture.md의 CrewAI 서브그래프).

    write (3번) → retrieve (RAG) → check (4번) ─┬─ 통과 → finish
         ↑                                      ├─ 수정 요청, 횟수 남음 → write
         └──────────────────────────────────────┘  수정 요청, 횟수 끝 → finish

- write·check는 구버전 CrewAI 3·4번(changhoon_review.crew)을 그대로 부른다. 팀원 코드는 고치지 않는다.
- retrieve는 RAG 자리다. 지금은 빈 결과를 돌려준다.
- 수정 루프의 상한(MAX_REVISIONS)은 0이다. 3번이 4번 피드백을 받지 못해 다시 써도 같은 의견이 나오기 때문이다.
  3번이 피드백을 받게 되면 2로 올린다.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

MAX_REVISIONS = 0  # 그림의 "수정 · 최대 2회". 3번이 피드백을 받게 되면 2로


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

    again = {"revisions": s.get("revisions", 0) + 1} if s.get("draft") is not None else {}  # 4번 수정 요청으로 다시 씀
    try:
        return {"draft": run_accounting_review(_package(s)), **again}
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
    g.add_conditional_edges("write", after_write, ["retrieve", "finish"])
    g.add_edge("retrieve", "check")
    g.add_conditional_edges("check", after_check, ["finish", "write"])
    g.add_edge("finish", END)
    return g.compile()
