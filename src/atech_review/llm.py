from __future__ import annotations

import os
from typing import Any

from crewai import LLM


def make_llm(llm_cfg: dict[str, Any]) -> LLM:
    model = os.environ.get("OPENAI_MODEL", "gpt-4.1-mini")
    # 추론 모델(gpt-5·o 계열)은 temperature 지정을 지원하지 않음
    if model.startswith(("gpt-5", "o1", "o3", "o4")):
        return LLM(model=model)
    return LLM(model=model, temperature=llm_cfg.get("temperature", 0))
