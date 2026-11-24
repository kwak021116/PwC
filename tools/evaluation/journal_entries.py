"""평가 전용: 사례 범위 안의 분개를 계정·방향·금액·개수로 비교한다. LLM 입력에는 사용하지 않는다."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter


def _account(value: str) -> str:
    # 계정 동의어를 임의로 합치지 않는다. 표기 차이만 정규화한다.
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", value)).casefold()


def _key(entry: dict, amount: int) -> tuple[str, str, int]:
    debit, credit = _account(entry["debit"]), _account(entry["credit"])
    if amount < 0:
        debit, credit, amount = credit, debit, -amount
    return debit, credit, amount


def compare_entries(case: dict, review: dict) -> dict:
    """거래 일부가 겹치는 타 사례 분개는 정답으로 세지 않고, 같은 금액의 여러 분개도 보존한다."""
    ids = set(case["transaction_ids"])
    findings = {(r["review_id"], f.get("finding_id")): f
                for r in review["reviews"] for f in r["findings"] if f.get("finding_id")}
    expected = Counter(_key(e, e["amount_krw"]) for e in case.get("adjustments", []))
    actual = Counter()
    unstructured, outside = [], []
    for adjustment in review.get("adjustments", []):
        targets = set(adjustment["txn_ids"])
        if adjustment["status"] != "done" or not ids & targets:
            continue
        if not targets <= ids:
            outside.append(adjustment["calc_id"])
            continue
        finding = findings.get((adjustment["review_id"], adjustment.get("finding_id")), {})
        entry = adjustment.get("journal_entry") or finding.get("journal_entry")
        if not entry:
            parts = [p.strip() for p in (finding.get("main_entry") or "").split("/")]
            if len(parts) == 2 and all(parts):
                entry = dict(zip(("debit", "credit"), parts, strict=True))
        if not entry or adjustment.get("amount") is None:
            unstructured.append(adjustment["calc_id"])
            continue
        actual[_key(entry, adjustment["amount"])] += 1

    def rows(counter):
        return [{"debit": d, "credit": c, "amount_krw": a, "count": n}
                for (d, c, a), n in sorted(counter.items())]

    missing, extra = expected - actual, actual - expected
    return {"expected_count": expected.total(), "matched_count": (expected & actual).total(),
            "missing": rows(missing), "unexpected": rows(extra), "unstructured": unstructured,
            "out_of_scope": outside, "all_expected_matched": not missing,
            "exact_match": not (missing or extra or unstructured or outside),
            "scope_check": "case transaction membership; per-entry truth transaction mapping unavailable"}
