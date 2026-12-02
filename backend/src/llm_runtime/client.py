"""OpenAI Responses API 직접 호출. 설정은 llm.yaml, API 키는 서버 .env에서만 읽는다."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .settings import load_llm_settings

PROJECT_ROOT = Path(__file__).resolve().parents[3]

_lock = threading.Lock()
_spent = [0.0]
_client: Any = None
_last = threading.local()  # 이 스레드의 마지막 ask_json 토큰 (input, output). 호출처별로 토큰을 따로 셀 때


class BudgetExceeded(RuntimeError):
    """실행 단위 예산(budget_usd_per_run)을 다 쓴 뒤의 호출."""


def spent_usd() -> float:
    with _lock:
        return _spent[0]


def last_usage() -> tuple[int, int]:
    """이 스레드에서 마지막으로 성공한 ask_json의 (입력 토큰, 출력 토큰)."""
    return getattr(_last, "usage", (0, 0))


def reset_budget() -> None:
    """새 실행을 시작할 때 누적 비용을 0으로 되돌린다."""
    with _lock:
        _spent[0] = 0.0


def _get_client() -> Any:
    global _client
    if _client is None:
        from dotenv import load_dotenv
        from openai import OpenAI

        load_dotenv(PROJECT_ROOT / ".env")
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("서버 .env에 OPENAI_API_KEY가 없습니다.")
        _client = OpenAI(api_key=api_key, timeout=load_llm_settings().timeout_seconds, max_retries=0)
    return _client


def _transient(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if status is not None:
        return status == 429 or status >= 500
    return type(exc).__name__ in ("APITimeoutError", "APIConnectionError")


def _create_with_retry(api: Any, kwargs: dict[str, Any], s: Any) -> tuple[Any, str]:
    """한 번의 시도 = 설정 등급(flex) → 거절되면 default 1회. 일시 오류(429·5xx·타임아웃)로 시도 전체가
    실패하면 overload_backoff_seconds × 2^n 기다렸다가 overload_retries번까지 다시 시도한다.
    일시 오류가 아니면(잘못된 요청 등) 재시도하지 않고 바로 올린다."""
    last: BaseException | None = None
    for attempt in range(1 + s.overload_retries):
        tiers = [kwargs["service_tier"]] + (["default"] if kwargs["service_tier"] == "flex" else [])
        for i, tier in enumerate(tiers):
            try:
                return api.responses.create(**{**kwargs, "service_tier": tier}), tier
            except Exception as exc:
                if not _transient(exc):
                    raise
                last = exc
                if i + 1 < len(tiers):
                    time.sleep(1)  # flex 거절 → 기본 등급으로
        if attempt < s.overload_retries:
            time.sleep(s.overload_backoff_seconds * 2**attempt)
    assert last is not None
    raise last


def first_json_object(text: str) -> dict[str, Any] | None:
    """본문이 순수 JSON이 아닐 때(두 번 이어 붙음, 앞에 메모)를 대비해 처음 온전한 객체를 읽는다."""
    dec, i = json.JSONDecoder(), text.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        i = text.find("{", i + 1)
    return None


def ask_json(
    instructions: str,
    prompt: str,
    schema: dict[str, Any],
    name: str,
    images: list[str] | None = None,
    profile: str | None = None,
    client: Any = None,
) -> tuple[dict[str, Any], float]:
    """엄격 JSON 스키마로 한 번 묻고 (결과, 이번 호출 비용 USD)를 돌려준다.

    schema는 strict 모드 규칙을 따른다: 모든 칸을 required에 넣고 additionalProperties: false.
    profile을 주면 llm.yaml의 profiles.<profile> 값을 쓴다. client는 테스트용 가짜 클라이언트.
    """
    s = load_llm_settings(profile)
    with _lock:
        if _spent[0] >= s.budget_usd_per_run:
            raise BudgetExceeded(f"실행 예산 {s.budget_usd_per_run} USD 소진")

    content: Any = prompt
    if images:
        content = [{"role": "user", "content": [
            {"type": "input_text", "text": prompt},
            *({"type": "input_image", "image_url": u, "detail": "low"} for u in images)]}]
    kwargs: dict[str, Any] = {
        "model": s.model,
        "instructions": instructions,
        "input": content,
        "max_output_tokens": s.max_output_tokens,
        "reasoning": {"effort": s.effort},
        "text": {"verbosity": s.verbosity,
                 "format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
        "store": False,
        "service_tier": s.service_tier,
    }
    if s.sends_temperature:
        kwargs["temperature"] = s.temperature

    resp, sent_tier = _create_with_retry(client or _get_client(), kwargs, s)
    tier = getattr(resp, "service_tier", None) or sent_tier
    usage = resp.usage
    _last.usage = (usage.input_tokens, usage.output_tokens)
    usd = s.cost_usd(usage.input_tokens, usage.output_tokens, tier)
    with _lock:
        _spent[0] += usd

    data = first_json_object(getattr(resp, "output_text", None) or "")
    if data is None:
        raise ValueError("JSON 아님")
    return data, usd
