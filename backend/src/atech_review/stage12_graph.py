"""To-Be 1·2 LangGraph: 원장 정규화 노드 → 거래순환 Screening 노드.

    START → normalize ─ 실패(헤더·필수 열·매핑 검증) → END (error)
                      └ 성공 → screening → END

팀 전체 그래프에서 이 두 노드가 맨 앞이다. 설계: backend/docs/screening-langgraph-design.md 4~6장.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .config import load_yaml
from .normalize import NormalizationError, normalize
from .schema import NormalizedData, ScreeningResult


class Stage12State(TypedDict, total=False):
    data_dir: Path
    files: dict[str, str]
    closing_date: date
    settings: dict[str, Any]
    normalized: NormalizedData
    data_quality: dict[str, Any]
    mapping_usage: dict[str, int]
    screening: ScreeningResult
    trace: dict[str, Any]
    usage: dict[str, int]
    error: str


def data_quality(data: NormalizedData, cols_cfg: dict[str, Any]) -> dict[str, Any]:
    """대사 실패와 원장에 없는 선택 열을 정리한다 (Screening이 수행할 수 없는 절차를 알리기 위해)."""
    missing = {}
    for m in data.column_mappings:
        optional = cols_cfg["ledgers"][m.ledger]["optional"]
        absent = [f for f in optional if f not in m.mapping]
        if absent:
            missing[m.ledger] = absent
    failed = [c.model_dump() for c in data.reconciliation if not c.passed]
    return {"reconciliation_failed": failed, "missing_optional_fields": missing,
            "column_mapping": {m.file: m.method for m in data.column_mappings}}


def build_stage12_graph(mapper=None, llm: Any = "default"):
    def node_normalize(state: Stage12State):
        cols = load_yaml("columns.yaml")
        try:
            data = normalize(Path(state["data_dir"]), state["files"], state["closing_date"].year, cols, mapper=mapper)
        except (NormalizationError, OSError) as error:  # 파일 없음·헤더·필수 열·매핑 검증 실패
            return {"error": f"{type(error).__name__}: {error}"}
        return {"normalized": data, "data_quality": data_quality(data, cols)}

    def after_normalize(state: Stage12State) -> str:
        return END if state.get("error") else "screening"

    def node_screening(state: Stage12State):
        from .cycle_screening import run_cycle_screening

        result, trace, usage = run_cycle_screening(state["normalized"], state["closing_date"], llm=llm)
        result.diagnostics["data_quality"] = state.get("data_quality", {})
        return {"screening": result, "trace": trace, "usage": usage}

    g = StateGraph(Stage12State)
    g.add_node("normalize", node_normalize)
    g.add_node("screening", node_screening)
    g.add_edge(START, "normalize")
    g.add_conditional_edges("normalize", after_normalize, ["screening", END])
    g.add_edge("screening", END)
    return g.compile()
