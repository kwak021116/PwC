import json
from types import SimpleNamespace

import pytest

from backend.services.token_usage import aggregate, capture_usage


def test_meter_counts_call_deltas_and_failed_calls(tmp_path, monkeypatch):
    class FakeCrew:
        def __init__(self):
            self.agents = [SimpleNamespace(role="결산검토 Screening 가지치기 담당", llm=SimpleNamespace(model="test"))]
            self.tokens = 0

        def calculate_usage_metrics(self):
            values = dict(
                prompt_tokens=self.tokens,
                completion_tokens=self.tokens // 2,
                total_tokens=self.tokens * 3 // 2,
                cached_prompt_tokens=self.tokens // 2,
                successful_requests=self.tokens // 10,
            )
            return SimpleNamespace(model_dump=lambda: values)

        def kickoff(self, fail=False):
            self.tokens += 10
            if fail:
                raise ValueError("failure after response")
            return "result"

    import crewai

    monkeypatch.setattr(crewai, "Crew", FakeCrew)
    original = FakeCrew.kickoff
    crew = FakeCrew()
    with capture_usage(tmp_path):
        assert crew.kickoff() == "result"
        with pytest.raises(ValueError):
            crew.kickoff(fail=True)
    assert FakeCrew.kickoff is original
    report = json.loads((tmp_path / "token_usage.json").read_text())
    assert report["finished"] is True
    assert report["totals"]["total_tokens"] == 30
    assert report["totals"]["cached_prompt_tokens"] == 10
    assert report["stages"][1]["crew_calls"] == 2
    assert report["stages"][3]["total_tokens"] == 0
    assert report["calls"][1]["succeeded"] is False
    assert report["missing_usage_calls"] == 0


def test_unknown_stage_stays_in_total():
    report = aggregate([{"stage": None, "usage_available": False, "total_tokens": 5}])
    assert report["totals"]["total_tokens"] == 5
    assert report["missing_usage_calls"] == 1
