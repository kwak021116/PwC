"""주장 커버리지 점검 (Code) — 순환 × 주장마다 이번 실행에서 실제로 수행된 절차가 있는지 남긴다.

설정의 coverage 표가 기준이다. 필요한 열이 없어 수행 불가가 된 절차는 빼고 센다. 그래서 같은 설계라도
원장 열 구성에 따라 "이번 실행에서 비어 있는 주장"이 결과에 드러난다.
"""

from __future__ import annotations

from typing import Any


def coverage_report(cfg: dict[str, Any], diagnostics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unavailable = {d["code"] for d in diagnostics if d.get("type") == "procedure_unavailable"}
    # LLM 문구 신호가 건너뛰어졌거나(키 없음·예산) 일부 배치가 실패하면 LLM 절차는 수행되지 않은 것으로 센다
    if any(d.get("type") in ("text_signals_skipped", "text_signals_failed") for d in diagnostics):
        unavailable |= {code for code, r in cfg["reasons"].items() if r.get("llm")}
    rows = []
    for cycle, assertions in cfg["coverage"].items():
        for assertion, spec in assertions.items():
            procedures = spec.get("procedures", [])
            ran = [p for p in procedures if p not in unavailable]
            if not procedures:
                status = "out_of_ledger"
            elif len(ran) == len(procedures):
                status = "covered"
            else:
                status = "partial" if ran else "not_run"
            rows.append({"cycle": cycle, "assertion": assertion, "status": status, "procedures": procedures,
                         "not_run": [p for p in procedures if p in unavailable], "note": spec.get("note")})
    return rows
