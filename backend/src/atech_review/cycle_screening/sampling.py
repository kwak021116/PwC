"""금액단위 표본추출 (Code) — 어떤 절차에도 포함되지 않은 나머지 모집단을 확률적으로 덮는다.

규칙이 없는 유형이면서 개별 중요 항목(수행중요성) 미만인 오류는 사유 코드로 잡을 수 없다. 그 나머지를
금액단위 표본추출(MUS)로 뽑아 확인 목록에 넣는다.

- 표본 간격 J = 수행중요성 / 신뢰계수 R. 금액이 J 이상인 전표는 반드시 뽑히고, 그 아래는 금액에 비례한 확률로 뽑힌다.
- 신뢰계수는 오류 0건 기대 기준 포아송 계수다 (신뢰수준 90% → 2.31, 95% → 3.0).
- 위험이 높아진 주장이 있거나 커버리지 표에 빈 절차(열 없음)가 있는 순환은 높은 신뢰수준을 쓴다.
- 시작점은 모집단 내용의 해시로 정한다. 같은 원장이면 같은 표본(재현성), 원장을 모르면 어디가 뽑힐지 알 수 없다
  (고정 시작점이면 간격만 알아도 피해 갈 수 있다).
- 금액은 절댓값으로 본다 (취소·반품 같은 음수 전표도 금액에 비례해 뽑힌다).
- 범위 사유로만 포함된 전표, LLM이 제외한 전표도 모집단에 남는다 (examined_txns).
- 표본 수 ≈ 나머지 모집단 금액 / J 라서 거래 건수가 아니라 금액과 중요성에 비례한다.
- 모집단이 불완전한 원장(원장 합계 < 재무요약, 발췌본)에서는 뽑지 않는다 (감사기준서 530 문단 A12). 표본 결과를
  모집단으로 추정할 수 없기 때문이다. 대신 진단으로 남기고 완전한 모집단 확보를 뒤 단계로 넘긴다 (HP-8).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any

from ..facts import LedgerIndex
from .models import RiskAssessment, Signal, Unit, UnitDecision
from .route import CYCLE_OF_LEDGER, examined_txns


def _start_fraction(population: list, sc: dict[str, Any]) -> float:
    """시작점 비율 [0, 1). 설정이 숫자면 그대로, "hashed"면 모집단(전표번호·금액) 해시에서 만든다."""
    start = sc.get("start", "hashed")
    if start != "hashed":
        return float(start)
    digest = hashlib.sha256("|".join(f"{t.txn_id}:{t.amount}" for t in population).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def residual_sample(units: dict[str, Unit], decisions: dict[str, UnitDecision], index: LedgerIndex,
                    risk: RiskAssessment, cfg: dict[str, Any], elevated: set[str],
                    coverage: list[dict[str, Any]]) -> tuple[dict[str, Unit], dict[str, UnitDecision], list[dict]]:
    sc = cfg["sampling"]
    if not sc.get("enabled", True):
        return units, decisions, []
    factors = {float(k): float(v) for k, v in sc["reliability_factors"].items()}
    covered = examined_txns(units, decisions, cfg, also=("XK-1",))
    gaps = {row["cycle"] for row in coverage if row["status"] in ("partial", "not_run")}
    new_units, new_decisions = dict(units), dict(decisions)
    diagnostics: list[dict[str, Any]] = []
    n = len(units)
    r = cfg["reasons"]["XS-1"]
    for ledger, txns in index.ledgers.items():
        cycle = CYCLE_OF_LEDGER[ledger]
        population = sorted((t for t in txns if t.txn_id not in covered and t.amount != 0),
                            key=lambda t: (t.date, t.txn_id))
        if not population:
            continue
        completeness = risk.indicators.get("ledger_completeness", {}).get(ledger, {})
        if completeness.get("status") == "incomplete" and sc.get("incomplete_population", "skip") == "skip":
            diagnostics.append({"type": "residual_sample_skipped", "ledger": ledger, "cycle": cycle,
                                "reason": "population_incomplete", "short_items": completeness["short_items"],
                                "checks": completeness["checks"], "population_rows": len(population),
                                "population_amount": sum(abs(t.amount) for t in population),
                                "note": "원장이 발췌본이라 표본 결과를 모집단으로 추정할 수 없음 — 완전한 원장 확보 필요"})
            continue
        high =cycle in gaps or any(key.startswith(f"{cycle}.") for key in elevated)
        confidence = float(sc["elevated_confidence"] if high else sc["confidence"])
        factor = factors[confidence]
        interval = risk.materiality.performance / factor
        picked, cum, next_pick = [], 0.0, interval * _start_fraction(population, sc)
        for t in population:
            cum += abs(t.amount)
            if cum > next_pick:
                picked.append(t)
                while next_pick < cum:
                    next_pick += interval
        by_party: dict[str, list] = defaultdict(list)
        for t in picked:
            by_party[t.counterparty_code].append(t)
        for code, items in sorted(by_party.items()):
            n += 1
            uid = f"U{n:03d}"
            fact = (f"나머지 모집단 금액단위 표본 (신뢰수준 {confidence:.0%}, 간격 {int(interval):,}원): "
                    + ", ".join(f"{t.txn_id} {t.date} {t.amount:,}원" for t in items))
            signal = Signal(code="XS-1", cycle=cycle, assertion="sample", effect="include",
                            priority=r.get("priority", "Low"), ledger=ledger, counterparty_code=code,
                            txn_ids=[t.txn_id for t in items], fact=fact)
            new_units[uid] = Unit(unit_id=uid, cycle=cycle, assertion="sample", ledger=ledger, counterparty_code=code,
                                  counterparty_name=index.profiles[ledger][code].counterparty_name,
                                  txn_ids=signal.txn_ids, amount=sum(t.amount for t in items), signals=[signal])
            new_decisions[uid] = UnitDecision(unit_id=uid, outcome="include", decided_by="Code",
                                              priority=signal.priority, reason=f"표본(XS-1) · {len(items)}건")
        reason = None
        if high:
            reason = "coverage_gap" if cycle in gaps else "elevated"
        diagnostics.append({"type": "residual_sample", "ledger": ledger, "population_rows": len(population),
                            "population_amount": sum(abs(t.amount) for t in population), "confidence": confidence,
                            "reliability_factor": factor, "interval": int(interval), "selected": len(picked),
                            "counterparties": len(by_party), "high_confidence_reason": reason})
    return new_units, new_decisions, diagnostics
