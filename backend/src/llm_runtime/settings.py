from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

LLM_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "llm.yaml"


class CrewAISettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_iter: int = Field(ge=1)


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"]
    temperature: float | None = None
    service_tier: Literal["flex", "default", "auto", "priority"]
    verbosity: Literal["low", "medium", "high"]
    max_output_tokens: int = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    overload_retries: int = Field(ge=0)
    overload_backoff_seconds: float = Field(ge=0)
    budget_usd_per_run: float = Field(gt=0)
    input_per_1m: float = Field(ge=0)
    output_per_1m: float = Field(ge=0)
    flex_discount: float = Field(gt=0, le=1)
    crewai: CrewAISettings
    profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_profiles(self) -> LLMSettings:
        for name in self.profiles:
            self.for_profile(name)  # 잘못된 키·값이면 설정을 읽을 때 바로 실패
        return self

    def for_profile(self, name: str | None) -> LLMSettings:
        """기본값에 프로필(llm.yaml의 profiles.<name>)을 덮어쓴 설정. name이 None이면 기본값."""
        if name is None:
            return self
        if name not in self.profiles:
            raise KeyError(f"llm.yaml에 '{name}' 프로필이 없습니다.")
        base = self.model_dump(exclude={"profiles"})
        return LLMSettings.model_validate(base | self.profiles[name])

    @property
    def sends_temperature(self) -> bool:
        """temperature는 추론을 끈(effort none) 호출에만 보낸다."""
        return self.effort == "none" and self.temperature is not None

    def cost_usd(self, input_tokens: int, output_tokens: int, tier: str | None) -> float:
        usd = input_tokens / 1e6 * self.input_per_1m + output_tokens / 1e6 * self.output_per_1m
        return usd * (self.flex_discount if tier == "flex" else 1.0)


@lru_cache(maxsize=1)
def _load_base() -> LLMSettings:
    with open(LLM_CONFIG_PATH, encoding="utf-8") as f:
        return LLMSettings.model_validate(yaml.safe_load(f))


def load_llm_settings(profile: str | None = None) -> LLMSettings:
    """llm.yaml 설정. profile을 주면 profiles.<profile>을 기본값 위에 덮어쓴다."""
    return _load_base().for_profile(profile)
