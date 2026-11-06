"""거래순환 기반 Screening (To-Be 2). 설계: backend/docs/screening-langgraph-design.md

    from atech_review.cycle_screening import run_cycle_screening
    result, trace, usage = run_cycle_screening(data, closing_date)
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any

from ..config import load_yaml
from ..schema import NormalizedData, ScreeningResult
from .graph import build_graph
from .text_signals import LLM

CONFIG_FILE = "cycle_screening.yaml"


def load_config() -> dict[str, Any]:
    return load_yaml(CONFIG_FILE)


def default_llm(cfg: dict[str, Any]) -> LLM | None:
    """API 키가 없으면 None (LLM 단계는 '제외하지 않음'으로 안전하게 끝난다)."""
    if not os.environ.get("OPENAI_API_KEY"):
        return None
    from .llm_client import OpenAIScreeningLLM

    return OpenAIScreeningLLM(cfg["llm"])


def run_cycle_screening(data: NormalizedData, closing: date, cfg: dict[str, Any] | None = None,
                        llm: LLM | None | str = "default") -> tuple[ScreeningResult, dict[str, Any], dict[str, int]]:
    cfg = cfg or load_config()
    model = default_llm(cfg) if llm == "default" else llm
    graph = build_graph(cfg, model)
    # 판정 배치(Send)의 동시 실행 수 상한 (처리량 한도·요청 폭주 방지)
    state = graph.invoke({"data": data, "closing_date": closing},
                         config={"max_concurrency": cfg["llm"].get("max_concurrency", 8)})
    trace = state["trace"]
    return state["result"], trace, trace["usage"]


__all__ = ["run_cycle_screening", "load_config", "build_graph", "CONFIG_FILE"]
