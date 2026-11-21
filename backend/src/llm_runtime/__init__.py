"""모든 LLM 호출이 공유하는 설정과 호출 진입점.

- 설정: backend/config/llm.yaml (load_llm_settings)
- 직접 호출: ask_json (OpenAI Responses API, 엄격 JSON, flex→default 1회, 예산 상한)
- CrewAI: make_crewai_llm (같은 설정으로 만든 crewai.LLM)
"""

from .client import BudgetExceeded, ask_json, first_json_object, reset_budget, spent_usd
from .crewai_llm import crewai_max_iter, crewai_spent, make_crewai_llm, reset_crewai_spent
from .settings import LLMSettings, load_llm_settings

__all__ = [
    "BudgetExceeded",
    "LLMSettings",
    "ask_json",
    "crewai_max_iter",
    "crewai_spent",
    "reset_crewai_spent",
    "first_json_object",
    "load_llm_settings",
    "make_crewai_llm",
    "reset_budget",
    "spent_usd",
]
