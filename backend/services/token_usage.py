"""Record CrewAI usage for one worker, without storing prompts or credentials."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_prompt_tokens", "successful_requests")


def aggregate(calls):
    totals = {field: sum(call.get(field, 0) for call in calls) for field in FIELDS}
    stages = []
    for stage in range(1, 7):
        subset = [call for call in calls if call["stage"] == stage]
        stages.append(
            {
                "stage": stage,
                "crew_calls": len(subset),
                **{field: sum(call.get(field, 0) for call in subset) for field in FIELDS},
            }
        )
    return {
        "totals": totals,
        "stages": stages,
        "calls": calls,
        "missing_usage_calls": sum(not call["usage_available"] for call in calls),
    }


@contextmanager
def capture_usage(directory):
    from crewai import Crew

    roles = {}
    for name, keys in (
        ("agents.yaml", {"column_mapping_agent": 1, "transaction_screening_agent": 2}),
        ("evidence_agents.yaml", {"evidence_review_agent": 3}),
        ("agent34/agents.yaml", {"accounting_review_agent": 5, "control_review_agent": 6}),
    ):
        config = yaml.safe_load((ROOT / "backend" / "config" / name).read_text(encoding="utf-8"))
        roles.update({config[key]["role"].strip(): stage for key, stage in keys.items()})
    calls = []
    started_at = datetime.now(UTC).isoformat()
    original = Crew.kickoff

    def save(finished=False):
        report = {"started_at": started_at, "finished": finished, **aggregate(calls)}
        temporary = directory / "token_usage.tmp"
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(directory / "token_usage.json")

    def measured(crew, *args, **kwargs):
        # LLM counters can be shared; record the delta for this invocation only.
        before = crew.calculate_usage_metrics().model_dump()
        succeeded = False
        try:
            result = original(crew, *args, **kwargs)
            succeeded = True
            return result
        finally:
            call = {
                "stage": roles.get(crew.agents[0].role.strip()),
                "model": str(getattr(crew.agents[0].llm, "model", "unknown")),
                "succeeded": succeeded,
                "usage_available": False,
            }
            try:
                after = crew.calculate_usage_metrics().model_dump()
                call.update({field: max(0, after.get(field, 0) - before.get(field, 0)) for field in FIELDS})
                call["usage_available"] = True
            except Exception:
                pass
            calls.append(call)
            save()

    # 거래순환 Screening은 CrewAI가 아니라 OpenAI SDK를 직접 호출하므로 별도 집계 지점을 등록한다.
    try:
        from atech_review.cycle_screening import llm_client as screening_llm
    except ImportError:
        screening_llm = None

    def direct(record):
        calls.append(record)
        save()

    if screening_llm is not None:
        screening_llm.USAGE_LISTENERS.append(direct)
    Crew.kickoff = measured
    save()
    try:
        yield
    finally:
        Crew.kickoff = original
        if screening_llm is not None and direct in screening_llm.USAGE_LISTENERS:
            screening_llm.USAGE_LISTENERS.remove(direct)
        save(finished=True)
