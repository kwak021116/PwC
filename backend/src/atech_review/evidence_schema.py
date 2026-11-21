"""3·4번(changhoon_review.controls)이 쓰는 검토 유형별 필수 증빙 요건.

0·1·2번은 쓰지 않는다. 3·4번이 `atech_review.evidence_schema`에서 가져가므로 이 위치에 둔다.
"""

from __future__ import annotations

REQUIRED_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "cutoff": ("reference_date", "transfer_condition", "condition_satisfied_date"),
    "annual_rebate": ("contract_period", "threshold", "rate"),
    "maintenance_limit": (
        "contract_limit",
        "work_nature",
        "work_scope_match",
        "completed_work_amounts",
        "completion_evidence",
    ),
    "evidence_only": (),
}
