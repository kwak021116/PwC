"""의견 생성 서브에이전트: Case 하나에 대한 서브그래프 (docs/architecture.md의 CrewAI 서브그래프).

    retrieve (RAG) → write (3번) → check (4번) ─┬─ 통과 → finish
                         ↑                      ├─ 수정 요청(Rework), 횟수 남음 → write (1회)
                         └──────────────────────┘  횟수 끝 → finish

- retrieve는 3번보다 먼저 2번 판정·계약 조건으로 K-IFRS 조항·공개 사례를 찾아 references에 담는다(graph/rag.py).
  3번은 첫 작성부터 references를 받아 조항을 인용한다.
- write·check는 CrewAI 3·4번(changhoon_review.crew)을 부른다. check(4번)는 references에 비추어 검수한다.
  의견 결론이 '직접' 조항과 어긋나면(standards_conflict) 4번이 Rework로 낸다.
- 4번이 수정을 요청(Rework)할 때만 write(3번)가 직전 초안, 4번 지적(수정 요청·통과 못 한 검사·기준 피드백),
  references를 받아 다시 쓴다. 상한(MAX_REVISIONS)은 1회. 기준 피드백(인용 보완)만으로는 다시 쓰지 않고
  회계사 참고로 화면에 보여 준다.
- 자료가 부족한 Case(증빙 Sufficient 아님)나 보류 의견(Pending)은 다시 써도 같으므로 다시 쓰지 않는다.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

MAX_REVISIONS = 1  # 4번 → 3번 재작성 최대 횟수


class OpinionState(TypedDict, total=False):
    package: dict  # ReviewPackage (json)
    draft: Any  # 3번 의견 초안 (AccountingReviewDraft)
    references: list[dict]  # RAG 검색 결과 (조항·사례·요약)
    control: Any  # 4번 검수 결과 (ControlReviewResult)
    revisions: int  # 4번 → 3번 수정 횟수
    history: list[dict]  # 다시 쓰기 전 회차의 초안·4번 결과와 다시 쓴 이유 (최종 결과만 남으면 루프 효과를 알 수 없다)
    error: str
    agent_results: Annotated[list[dict], operator.add]  # 부모 그래프로 올라가는 Case 결과


def _package(s: OpinionState):
    from changhoon_review.models import ReviewPackage

    return ReviewPackage.model_validate(s["package"])


def rewrite_reasons(control) -> list[str]:
    """4번 결과에서 다시 쓰게 만든 이유: 수정 요청(Rework)과 RAG 기준 피드백을 구분한다."""
    reasons = []
    if getattr(control, "disposition", "Pass") != "Pass":
        reasons.append("수정 요청")
    if getattr(control, "standards_feedback", None):
        reasons.append("기준 피드백")
    return reasons


def _dump(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _round(draft, control) -> dict:
    return {"reasons": rewrite_reasons(control), "accounting_review": _dump(draft), "control_review": _dump(control)}


def write_node(s: OpinionState) -> OpinionState:
    """3번 · 회계 의견 작성. 첫 작성부터 RAG 결과를 받고, 4번 수정 요청으로 다시 쓸 때는 직전 초안·4번 결과도 받는다."""
    from changhoon_review.crew import run_accounting_review

    if s.get("draft") is None:
        revision, again = None, {}
    else:
        revision = {"draft": s["draft"], "control": s.get("control")}
        again = {"revisions": s.get("revisions", 0) + 1,
                 "history": [*s.get("history", []), _round(s["draft"], s.get("control"))]}
    try:
        draft = run_accounting_review(_package(s), revision=revision, references=s.get("references"))
        return {"draft": draft, **again}
    except Exception as exc:  # noqa: BLE001 — 한 Case가 실패해도 나머지는 계속, 실패한 Case는 사람에게
        return {"error": f"3번 실패 ({type(exc).__name__})"}


def retrieve_node(s: OpinionState) -> OpinionState:
    """RAG · 감사 기준·공개 사례 검색. 실패해도 계속한다(이유는 references의 summary에)."""
    from atech_review.graph import rag

    return {"references": rag.retrieve(s["package"])}


def check_node(s: OpinionState) -> OpinionState:
    """4번 · 통제 검수."""
    from changhoon_review.crew import run_control_review

    try:
        return {"control": run_control_review(_package(s), s["draft"], references=s.get("references"))}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"4번 실패 ({type(exc).__name__})"}


def after_write(s: OpinionState) -> str:
    return "finish" if s.get("error") else "check"


def after_check(s: OpinionState) -> str:
    control = s.get("control")
    if s.get("error") or s.get("revisions", 0) >= MAX_REVISIONS or getattr(s.get("draft"), "status", None) == "Pending":
        return "finish"
    if _package(s).evidence_review.status != "Sufficient":  # 3번이 LLM 없이 같은 보류 초안을 낼 뿐이다
        return "finish"
    # 기준 피드백(인용 보완)만으로는 다시 쓰지 않는다. 첫 작성부터 references를 받았기 때문이다
    return "write" if "수정 요청" in rewrite_reasons(control) else "finish"


def finish_node(s: OpinionState) -> OpinionState:
    """3·4번 결과를 Case 결과로 묶는다. 상태 규칙은 팀원의 run_review_package와 같다."""
    from changhoon_review.models import AgentReviewResponse

    package = _package(s)
    if s.get("error"):
        return {"agent_results": [{"case_id": package.case.case_id, "processing_state": "Failed",
                                   "error": s["error"], "references": s.get("references", [])}]}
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
                               "revision_history": s.get("history", []), "references": s.get("references", [])}]}


def build_opinion_graph():
    g = StateGraph(OpinionState)
    for name, fn in [("write", write_node), ("retrieve", retrieve_node), ("check", check_node),
                     ("finish", finish_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "write")
    g.add_conditional_edges("write", after_write, ["check", "finish"])  # Q2: 초안 작성 성공 시 검수로, 오류 시 실패 결과 정리
    g.add_conditional_edges("check", after_check, ["finish", "write"])  # Q3: 오류 없이 검수 미통과(Rework)·자료 충분·보완 횟수 남으면 재작성, 아니면 결과 정리
    g.add_edge("finish", END)
    return g.compile()
