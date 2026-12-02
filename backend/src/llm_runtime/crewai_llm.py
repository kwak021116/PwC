"""CrewAI Agent용 LLM. ask_json과 같은 llm.yaml 설정을 Responses API로 보낸다."""

from __future__ import annotations

import threading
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


_SPENT = {"usd": 0.0, "calls": 0, "input_tokens": 0, "output_tokens": 0}
_LOCK = threading.Lock()
_LISTENING: list[bool] = []


def crewai_spent() -> dict[str, float]:
    """이 프로세스에서 CrewAI가 쓴 비용·호출 수 (reset_crewai_spent 이후). ask_json 예산과는 따로 센다."""
    with _LOCK:
        return {"usd": round(_SPENT["usd"], 6), "calls": _SPENT["calls"], "input_tokens": _SPENT["input_tokens"],
                "output_tokens": _SPENT["output_tokens"]}


def reset_crewai_spent() -> None:
    with _LOCK:
        _SPENT.update(usd=0.0, calls=0, input_tokens=0, output_tokens=0)


def _listen(profile: str | None) -> None:
    """CrewAI의 LLM 호출 완료 이벤트에서 토큰 사용량을 받아 llm.yaml 단가로 합산한다 (한 번만 등록)."""
    if _LISTENING:
        return
    from crewai.events import crewai_event_bus
    from crewai.events.types.llm_events import LLMCallCompletedEvent

    settings = load_llm_settings(profile)

    @crewai_event_bus.on(LLMCallCompletedEvent)
    def _completed(_source: Any, event: Any) -> None:
        usage = event.usage or {}
        usd = settings.cost_usd(usage.get("prompt_tokens", 0) or 0, usage.get("completion_tokens", 0) or 0,
                                settings.service_tier)
        with _LOCK:
            _SPENT["usd"] += usd
            _SPENT["calls"] += 1
            _SPENT["input_tokens"] += usage.get("prompt_tokens", 0) or 0
            _SPENT["output_tokens"] += usage.get("completion_tokens", 0) or 0

    _LISTENING.append(True)


def make_crewai_llm(profile: str | None = None) -> Any:
    """profile을 주면 llm.yaml의 profiles.<profile> 값으로 기본값을 덮어쓴다 (예: "subgraph")."""
    from crewai import LLM

    _listen(profile)
    return LLM(**crewai_llm_kwargs(profile))


def crewai_max_iter(profile: str | None = None) -> int:
    return load_llm_settings(profile).crewai.max_iter
