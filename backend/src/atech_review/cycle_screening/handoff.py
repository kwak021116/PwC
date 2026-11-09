"""뒤 단계 인계 (Code) — Case로 만들 수 없지만 뒤 단계가 반드시 다뤄야 할 것을 정리한다.

- ledger_findings: 원장 전반에 퍼진 이상(희소성 필터로 개별 사유에서 뺀 신호), 결산 분기 체계적 변화, 계정 추세 진단.
  넓게 퍼진 이탈은 무시할 잡음이 아니라 체계적 오류·통제 미비의 징후다 → 통제 검토 노드로 넘긴다.
- required_procedures: 원장 단계로 수행할 수 없는 표준 절차 (결산 후 기간 대조, 미기록부채 탐색, 조회, 분개 테스트).
- coverage_gaps: 이번 실행에서 수행되지 못했거나 원장 밖인 주장.
"""

from __future__ import annotations

from typing import Any

FINDING_TYPES = ("common_signal", "systematic_shift")
TREND_CODES = ("PT-1", "PT-2")


def build_handoff(cfg: dict[str, Any], diagnostics: list[dict[str, Any]],
                  coverage: list[dict[str, Any]]) -> dict[str, Any]:
    names = {code: r.get("name", code) for code, r in cfg["reasons"].items()}
    findings = []
    for d in diagnostics:
        if d.get("type") in FINDING_TYPES or (d.get("type") == "diagnostic" and d.get("code") in TREND_CODES):
            code = d.get("code")
            findings.append({"kind": d["type"], "code": code, "name": names.get(code, code),
                             **{k: v for k, v in d.items() if k not in ("type", "code", "name")}})
    gaps = [{"cycle": r["cycle"], "assertion": r["assertion"], "status": r["status"], "not_run": r["not_run"],
             "note": r.get("note")} for r in coverage if r["status"] != "covered"]
    # 발췌본 원장: 표본을 뽑지 않았으므로 뒤 단계가 완전한 모집단을 확보해야 한다 (HP-8)
    limits = [{k: d[k] for k in ("ledger", "cycle", "reason", "short_items", "checks", "note")}
              for d in diagnostics if d.get("type") == "residual_sample_skipped"]
    return {"ledger_findings": findings, "required_procedures": cfg["handoff"]["required_procedures"],
            "coverage_gaps": gaps, "population_limits": limits}
