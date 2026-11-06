"""Screening 전용 LLM 호출 (OpenAI Responses API 직접 호출).

CrewAI LLM 래퍼로는 service_tier·prompt_cache_options를 넘기기 어려워 SDK를 직접 쓴다.
설정 근거: backend/docs/screening-langgraph-design.md 9장.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from .models import LLMCall

# token_usage.capture_usage 같은 집계기가 등록한다 (호출 1건마다 dict 하나).
USAGE_LISTENERS: list[Callable[[dict[str, Any]], None]] = []

REASONING_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def _publish(call: LLMCall) -> None:
    record = {
        "stage": 2,
        "node": call.node,
        "model": call.model,
        "succeeded": call.succeeded,
        "usage_available": call.succeeded,
        "prompt_tokens": call.input_tokens,
        "completion_tokens": call.output_tokens,
        "total_tokens": call.input_tokens + call.output_tokens,
        "cached_prompt_tokens": call.cached_tokens,
        "successful_requests": int(call.succeeded),
    }
    for listener in list(USAGE_LISTENERS):
        try:
            listener(record)
        except Exception:  # noqa: BLE001 — 집계 실패가 판정을 막지 않게 한다
            pass


class OpenAIScreeningLLM:
    def __init__(self, llm_cfg: dict[str, Any], client: Any | None = None):
        import openai

        self._openai = openai
        self.client = client or openai.OpenAI()
        self.model = os.environ.get("SCREENING_MODEL", llm_cfg["model"])
        self.verbosity = llm_cfg.get("verbosity")
        self.service_tier = llm_cfg.get("service_tier")
        self.reasoning = self.model.startswith(REASONING_PREFIXES)

    def _kwargs(self, system: str, user: str, schema: type[BaseModel], effort: str,
                max_output_tokens: int, tier: str | None) -> dict[str, Any]:
        # responses.parse()는 형식 오류 시 예외를 던져 사용량을 잃는다. create()로 받고 직접 검증한다.
        from openai.lib._parsing._responses import type_to_text_format_param

        text: dict[str, Any] = {"format": type_to_text_format_param(schema)}
        kwargs: dict[str, Any] = {
            "model": self.model,
            "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "text": text,
            "max_output_tokens": max_output_tokens,
        }
        if self.reasoning:
            kwargs["reasoning"] = {"effort": effort}
            if self.verbosity:
                text["verbosity"] = self.verbosity
            # 배치마다 표가 달라 캐시 적중이 거의 없다. implicit 모드의 캐시 쓰기 할증(1.25배)을 끈다.
            kwargs["extra_body"] = {"prompt_cache_options": {"mode": "explicit"}}
        if not self.reasoning or effort == "none":
            kwargs["temperature"] = 0
        if tier:
            kwargs["service_tier"] = tier
        return kwargs

    def parse(self, node: str, system: str, user: str, schema: type[BaseModel], effort: str,
              max_output_tokens: int) -> tuple[BaseModel | None, LLMCall]:
        tiers = [self.service_tier, None] if self.service_tier else [None]
        transient = (self._openai.RateLimitError, self._openai.APITimeoutError, self._openai.APIConnectionError,
                     self._openai.InternalServerError)
        last_error = None
        started = time.perf_counter()
        for tier in tiers:
            started = time.perf_counter()
            try:
                response = self.client.responses.create(
                    **self._kwargs(system, user, schema, effort, max_output_tokens, tier))
            except transient as error:  # flex 자원 부족 등 → 기본 등급으로 한 번 더
                last_error = f"{type(error).__name__}: {str(error)[:200]}"
                continue
            except Exception as error:  # noqa: BLE001
                last_error = f"{type(error).__name__}: {str(error)[:200]}"
                break
            usage = response.usage
            details = getattr(usage, "input_tokens_details", None)
            call = LLMCall(
                node=node, model=self.model, effort=effort, service_tier=getattr(response, "service_tier", tier),
                input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                cached_tokens=getattr(details, "cached_tokens", 0) or 0,
                cache_write_tokens=getattr(details, "cache_write_tokens", 0) or 0,
                reasoning_tokens=getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0,
                seconds=round(time.perf_counter() - started, 2))
            parsed: BaseModel | None = None
            status = getattr(response, "status", "completed")
            if status != "completed":
                call.succeeded = False
                call.error = f"응답이 완료되지 않음 (status={status})"
            else:
                try:
                    parsed = schema.model_validate_json(response.output_text)
                except ValidationError as error:
                    call.succeeded = False
                    call.error = f"출력이 스키마와 맞지 않음: {str(error)[:200]}"
            _publish(call)
            return parsed, call
        call = LLMCall(node=node, model=self.model, effort=effort, succeeded=False, error=last_error,
                       seconds=round(time.perf_counter() - started, 2))
        _publish(call)
        return None, call
