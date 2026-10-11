"""3단계 이후 Agent가 원장을 조회할 때 쓸 수 있는 Code Tool (To-Be 1·2 실행 경로에서는 쓰지 않는다).

조회·집계·비교 계산은 Python이 하고, 무엇을 더 볼지는 Agent가 정한다. 모든 호출은 ToolTracker에 기록한다.
2단계 가지치기는 필요한 계산을 표에 미리 넣어 Tool 없이 1회 호출로 끝낸다 (Tool을 쓰면 호출마다 표 전체가
다시 전송되어 토큰이 크게 늘었다).

    from atech_review.facts import LedgerIndex
    from atech_review.tools import ToolTracker, make_tools
    tools = make_tools(LedgerIndex(s12.data, ctx), ToolTracker(), stage="evidence")   # Agent(tools=tools)
"""

from __future__ import annotations

import threading
from typing import Any

from crewai.tools import tool

from .facts import LedgerIndex
from .schema import ToolCall


class ToolTracker:
    """Tool 호출 기록. 여러 Crew가 병렬로 돌 수 있어 잠금을 쓴다."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []
        self._lock = threading.Lock()

    def record(self, stage: str, tool_name: str, args: dict[str, Any], txn_ids: list[str]) -> None:
        with self._lock:
            self.calls.append(ToolCall(stage=stage, tool=tool_name, args=args, returned_txn_ids=txn_ids))


def _ledger(value: str) -> str | None:
    v = (value or "").strip().upper()
    return {"AR": "AR", "매출": "AR", "SALES": "AR", "AP": "AP", "비용": "AP", "EXPENSE": "AP"}.get(v)


def make_tools(index: LedgerIndex, tracker: ToolTracker, stage: str) -> list:
    @tool("counterparty_profile")
    def counterparty_profile(ledger: str, counterparty_code: str) -> str:
        """거래처 1곳의 연간 이력: 건수·합계·순위·거래한 달, 필드별 분포(금액·수량·단가·출고일 차이·품목·비고 등),
        전체 거래 목록. ledger는 'AR'(매출원장) 또는 'AP'(비용원장). 거래처는 코드·이름·'이름(코드)' 모두 가능."""
        lg = _ledger(ledger)
        if not lg:
            return "ledger는 'AR'(매출원장) 또는 'AP'(비용원장)만 가능합니다."
        resolved = index.resolve(lg, counterparty_code)
        if resolved is None:
            return f"{lg} 원장에서 거래처 '{counterparty_code}'를 찾을 수 없습니다. 코드나 이름을 확인하세요."
        code = resolved[1]
        text, ids = index.profile_detail(lg, code)
        tracker.record(stage, "counterparty_profile", {"ledger": lg, "counterparty_code": code}, ids)
        return text

    @tool("compare_to_history")
    def compare_to_history(txn_id: str) -> str:
        """거래 1건과 같은 거래처의 다른 거래를 같은 필드끼리 나란히 보여준다(금액 비율, 필드별 분포, 거래 목록).
        다른 거래가 없으면 '비교 대상 없음'으로 알려준다."""
        txn_id = (txn_id or "").strip()
        if txn_id not in index.by_id:
            return f"전표번호 {txn_id}가 원장에 없습니다."
        text, ids = index.compare(txn_id)
        tracker.record(stage, "compare_to_history", {"txn_id": txn_id}, ids)
        return text

    return [counterparty_profile, compare_to_history]
