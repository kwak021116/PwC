"""CrewAI Agent용 LLM. ask_json과 같은 llm.yaml 설정을 Responses API로 보낸다."""

from __future__ import annotations

from typing import Any

from .settings import load_llm_settings


def crewai_llm_kwargs(profile: str | None = None) -> dict[str, Any]:
    """crewai.LLM에 넘길 인자 (테스트에서 설정 반영 여부를 확인할 수 있게 분리)."""
    s = load_llm_settings(profile)
    kwargs: dict[str, Any] = {
        "model": s.model,
        "api": "responses",
        "reasoning_effort": s.effort,
        "max_tokens": s.max_output_tokens,
        "timeout": s.timeout_seconds,
        "max_retries": 0,
        "store": False,
        "additional_params": {"service_tier": s.service_tier, "text": {"verbosity": s.verbosity}},
    }
    if s.sends_temperature:
        kwargs["temperature"] = s.temperature
    return kwargs


def make_crewai_llm(profile: str | None = None) -> Any:
    """profile을 주면 llm.yaml의 profiles.<profile> 값으로 기본값을 덮어쓴다 (예: "subgraph")."""
    from crewai import LLM

    return LLM(**crewai_llm_kwargs(profile))


def crewai_max_iter(profile: str | None = None) -> int:
    return load_llm_settings(profile).crewai.max_iter
