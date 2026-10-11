"""To-Be 1 보조 (AI) — 동의어 사전으로 열을 찾지 못했을 때 열 이름의 의미를 해석해 매핑을 제안한다.

제안된 매핑은 normalize.validate_mapping(Code)이 실제 데이터로 검증한 뒤에만 쓴다.
"""

from __future__ import annotations

import json
from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import BaseModel, Field

from .config import load_yaml
from .llm import make_llm


class FieldMatch(BaseModel):
    field: str = Field(description="스키마 필드 이름")
    header: str | None = Field(description="대응하는 원본 열 이름 그대로, 없으면 null")


class ColumnMappingDraft(BaseModel):
    matches: list[FieldMatch]


def make_ai_mapper(llm_cfg: dict[str, Any], usage: dict[str, int] | None = None):
    agents_cfg = load_yaml("agents.yaml")
    tasks_cfg = load_yaml("tasks.yaml")

    def mapper(
        ledger: str,
        headers: list[str],
        sample_rows: list[list[Any]],
        missing_fields: list[str],
        descriptions: dict[str, str],
        feedback: str | None,
    ) -> dict[str, str]:
        agent = Agent(config=agents_cfg["column_mapping_agent"], llm=make_llm(llm_cfg), allow_delegation=False)
        task = Task(config=tasks_cfg["column_mapping_task"], agent=agent, output_pydantic=ColumnMappingDraft)
        crew = Crew(agents=[agent], tasks=[task], process=Process.sequential)
        out = crew.kickoff(inputs={
            "ledger": "매출원장" if ledger == "AR" else "비용원장",
            "headers": json.dumps(headers, ensure_ascii=False),
            "samples": json.dumps(sample_rows, ensure_ascii=False, default=str),
            "fields": "\n".join(f"- {f}: {descriptions[f]}" for f in missing_fields),
            "feedback": feedback or "(없음)",
        })
        if usage is not None and crew.usage_metrics:
            for k, v in crew.usage_metrics.model_dump().items():
                if isinstance(v, int):
                    usage[k] = usage.get(k, 0) + v
        draft = out.pydantic if isinstance(out.pydantic, ColumnMappingDraft) else \
            ColumnMappingDraft.model_validate_json(out.raw)
        return {m.field: m.header for m in draft.matches if m.header}

    return mapper
