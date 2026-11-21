"""공용 LLM 설정·호출: llm.yaml이 모든 호출에 그대로 반영되는지. 실제 API는 호출하지 않는다."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import llm_runtime
from llm_runtime import client as client_mod
from llm_runtime.crewai_llm import crewai_llm_kwargs

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"reason": {"type": "string"}, "answer": {"type": "string", "enum": ["예", "아니오", "모름"]}},
    "required": ["reason", "answer"],
}


class FakeError(Exception):
    def __init__(self, status_code):
        self.status_code = status_code


class FakeClient:
    """responses.create 호출을 기록하고, 정해 둔 오류·응답을 차례로 돌려준다."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.responses = self

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def _resp(text='{"reason": "r", "answer": "예"}', tier="flex", inp=100_000, out=0):
    return SimpleNamespace(output_text=text, service_tier=tier,
                           usage=SimpleNamespace(input_tokens=inp, output_tokens=out))


@pytest.fixture(autouse=True)
def _fresh_budget(monkeypatch):
    monkeypatch.setattr(client_mod.time, "sleep", lambda _: None)
    llm_runtime.reset_budget()
    yield
    llm_runtime.reset_budget()


def test_settings_file_is_single_source():
    s = llm_runtime.load_llm_settings()
    assert s.model and s.effort and s.service_tier
    assert Path(llm_runtime.settings.LLM_CONFIG_PATH).name == "llm.yaml"


def test_ask_json_sends_configured_parameters():
    s = llm_runtime.load_llm_settings()
    fake = FakeClient(_resp())
    data, _ = llm_runtime.ask_json("지시", "질문", SCHEMA, "yes_no", client=fake)
    assert data == {"reason": "r", "answer": "예"}
    sent = fake.calls[0]
    assert sent["model"] == s.model and sent["reasoning"] == {"effort": s.effort}
    assert sent["service_tier"] == s.service_tier and sent["max_output_tokens"] == s.max_output_tokens
    assert sent["text"]["verbosity"] == s.verbosity and sent["text"]["format"]["strict"] is True
    assert sent["store"] is False
    assert ("temperature" in sent) == s.sends_temperature


def test_flex_rejection_falls_back_to_default_once(monkeypatch):
    s = llm_runtime.load_llm_settings().model_copy(update={"service_tier": "flex"})
    monkeypatch.setattr(client_mod, "load_llm_settings", lambda profile=None: s)
    fake = FakeClient(FakeError(429), _resp(tier="default"))
    llm_runtime.ask_json("지시", "질문", SCHEMA, "yes_no", client=fake)
    assert [c["service_tier"] for c in fake.calls] == ["flex", "default"]

    with pytest.raises(FakeError):  # 일시 오류가 아니면 재시도하지 않는다
        llm_runtime.ask_json("지시", "질문", SCHEMA, "yes_no", client=FakeClient(FakeError(400)))


def test_overload_retries_with_backoff_then_succeeds(monkeypatch):
    s = llm_runtime.load_llm_settings().model_copy(
        update={"service_tier": "flex", "overload_retries": 2, "overload_backoff_seconds": 5})
    monkeypatch.setattr(client_mod, "load_llm_settings", lambda profile=None: s)
    waits = []
    monkeypatch.setattr(client_mod.time, "sleep", waits.append)
    # 1차 시도: flex 503 → default 503, 2차 시도: flex 503 → default 성공
    fake = FakeClient(FakeError(503), FakeError(503), FakeError(503), _resp(tier="default"))
    data, _ = llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=fake)
    assert data["answer"] == "예"
    assert [c["service_tier"] for c in fake.calls] == ["flex", "default", "flex", "default"]
    assert waits == [1, 5, 1]  # 등급 전환 1초, 시도 사이 5초(다음은 10초)


def test_overload_gives_up_after_configured_retries(monkeypatch):
    s = llm_runtime.load_llm_settings().model_copy(
        update={"service_tier": "default", "overload_retries": 1, "overload_backoff_seconds": 0})
    monkeypatch.setattr(client_mod, "load_llm_settings", lambda profile=None: s)
    fake = FakeClient(FakeError(503), FakeError(503))
    with pytest.raises(FakeError):
        llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=fake)
    assert len(fake.calls) == 2


def test_cost_uses_flex_discount_and_budget_blocks_next_call(monkeypatch):
    s = llm_runtime.load_llm_settings().model_copy(update={"budget_usd_per_run": 0.05})
    monkeypatch.setattr(client_mod, "load_llm_settings", lambda profile=None: s)
    _, usd = llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=FakeClient(_resp(tier="flex")))
    assert usd == pytest.approx(0.1 * s.input_per_1m * s.flex_discount)
    _, usd = llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=FakeClient(_resp(tier="default")))
    assert usd == pytest.approx(0.1 * s.input_per_1m)

    big = _resp(tier="default", inp=10_000_000)  # 이 호출로 예산을 넘긴다
    llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=FakeClient(big))
    with pytest.raises(llm_runtime.BudgetExceeded):
        llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=FakeClient(_resp()))


def test_first_json_object_handles_noise():
    assert llm_runtime.first_json_object('메모 {"a": 1}{"a": 2}') == {"a": 1}
    assert llm_runtime.first_json_object("JSON 없음") is None
    with pytest.raises(ValueError, match="JSON"):
        llm_runtime.ask_json("지시", "질문", SCHEMA, "n", client=FakeClient(_resp(text="잘린 응답 {")))


def test_crewai_llm_uses_same_settings():
    s = llm_runtime.load_llm_settings()
    kw = crewai_llm_kwargs()
    assert kw["model"] == s.model and kw["api"] == "responses"
    assert kw["reasoning_effort"] == s.effort and kw["max_tokens"] == s.max_output_tokens
    assert kw["additional_params"] == {"service_tier": s.service_tier, "text": {"verbosity": s.verbosity}}
    assert kw["max_retries"] == 0 and kw["store"] is False
    assert llm_runtime.crewai_max_iter() == s.crewai.max_iter


def test_subgraph_profile_runs_on_default_tier_and_keeps_other_values():
    base = llm_runtime.load_llm_settings()
    sub = llm_runtime.load_llm_settings("subgraph")
    assert sub.service_tier == "default"
    assert sub.model_dump(exclude={"service_tier", "profiles"}) == base.model_dump(exclude={"service_tier", "profiles"})
    assert crewai_llm_kwargs("subgraph")["additional_params"]["service_tier"] == "default"
    with pytest.raises(KeyError):
        llm_runtime.load_llm_settings("없는프로필")


def test_subgraph_uses_subgraph_profile():
    """3·4번 서브그래프는 subgraph 프로필로 LLM을 만든다."""
    root = Path(llm_runtime.__file__).resolve().parents[1]
    text = (root / "changhoon_review" / "crew.py").read_text(encoding="utf-8")
    assert 'make_crewai_llm("subgraph")' in text


def test_no_llm_settings_outside_llm_yaml():
    """모델명·OPENAI_MODEL을 코드에 직접 쓰지 않는다 (llm.yaml 한 곳에서만)."""
    root = Path(llm_runtime.__file__).resolve().parents[3]
    files = [p for d in ("backend/src", "backend/routers", "backend/services", "backend/workers", "scripts")
             for p in (root / d).rglob("*") if p.suffix in (".py", ".ps1")]
    offenders = [str(p.relative_to(root)) for p in files
                 if "OPENAI_MODEL" in p.read_text(encoding="utf-8") or "gpt-4" in p.read_text(encoding="utf-8")]
    assert offenders == []
