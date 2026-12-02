"""3·4번이 RAG 결과를 쓰는 부분(crew.py). LLM은 부르지 않고 _run_task를 바꿔 입력과 결과 조립만 확인한다."""

import json
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parent / "fixtures" / "rag_package_CR003.json"
REFS = [
    {"type": "clause", "기준서": "1115", "문단범위": "B83~B86", "소제목": "미인도청구약정", "판정": "직접",
     "이유": "출하 전 매출", "본문": "미인도청구약정은 …"},
    {"type": "case", "id": "FSS-1", "유형": "지적사례", "title": "미인도 매출", "판정": "참고",
     "이유": "사실 구조가 다름", "결론": "c", "판단_이유": "문단 B81 요건 미충족", "관련기준서": "1115"},
    {"type": "summary", "judged": True, "note": "n", "direct_clause_found": True, "direct_case_found": False},
]


@pytest.fixture
def package():
    from changhoon_review.models import ReviewPackage

    if not Path(PACKAGE).exists():
        pytest.skip("세트 A 패키지 없음")
    return ReviewPackage.model_validate(json.loads(Path(PACKAGE).read_text(encoding="utf-8")))


def _draft(case_id, status="Review"):
    from changhoon_review.models import AccountingReviewDraft

    return AccountingReviewDraft(case_id=case_id, risk="High", evidence="Sufficient", status=status, issue="i",
                                 opinion="o", action="a")


def test_standards_json_formats_clauses_and_cases():
    from changhoon_review.crew import NO_STANDARDS, standards_json

    assert standards_json(None) == NO_STANDARDS
    assert standards_json([{"type": "summary", "error": "벡터DB 없음"}]) == NO_STANDARDS
    out = json.loads(standards_json(REFS))
    assert out["조항"][0]["조항"] == "K-IFRS 제1115호 문단 B83~B86" and out["조항"][0]["판정"] == "직접"
    case = out["사례"][0]
    assert case["사례"] == "FSS-1" and case["판단_이유"] == "문단 B81 요건 미충족"
    assert case["판정_이유"] == "사실 구조가 다름" and case["관련기준서"] == "1115" and "쟁점" not in case
    assert out["검색_요약"] == {"직접_조항_있음": True, "직접_사례_있음": False, "메모": "n"}


def test_control_review_uses_standards(monkeypatch, package):
    import changhoon_review.crew as crew
    from changhoon_review.models import ControlAgentFindings, ControlReferenceRepair

    seen = {}

    def fake(agent, task, model, inputs, verbose=False):
        seen.setdefault(task, inputs)
        if model is ControlReferenceRepair:
            return ControlReferenceRepair(reviewed_reference_ids=[])
        return ControlAgentFindings(
            opinion_supported=True, opinion_review="ok", accounting_reasoning_supported=True,
            accounting_reasoning_review="ok", finding_resolution_supported=True, finding_resolution_review="ok",
            disposition_supported=True, disposition_review="ok", normal_treatment_supported=None,
            normal_treatment_review="", accountant_handoff_summary="s", standards_conflict=bool(conflict),
            standards_review=conflict or "",
            standards_feedback=["K-IFRS 제1115호 문단 B83: 요건 대응", "K-IFRS 제1115호 문단 B83: 요건 대응"])

    monkeypatch.setattr(crew, "_run_task", fake)
    draft = _draft(package.case.case_id)

    conflict = ""
    result = crew.run_control_review(package, draft, references=REFS)
    check = next(c for c in result.checks if c.code == "AI_STANDARDS_CONSISTENT")
    assert check.passed is True and result.standards_feedback == ["K-IFRS 제1115호 문단 B83: 요건 대응"]
    assert "제1115호" in seen["control_review_task"]["standards_json"]

    # '직접' 조항(B83~B86)을 번호로 짚은 충돌만 검수 실패
    conflict = "K-IFRS 제1115호 문단 B83: 인수 전 매출 인식과 어긋남"
    result = crew.run_control_review(package, draft, references=REFS)
    check = next(c for c in result.checks if c.code == "AI_STANDARDS_CONSISTENT")
    assert check.passed is False and result.disposition == "Rework"
    assert any("회계기준" in r for r in result.rework_requests)

    # 번호가 없거나, 검색 결과에 없거나, '직접'이 아닌 근거면 실패로 두지 않고 보완 의견으로 넘긴다
    for conflict in ["제1115호 B83과 어긋남", "K-IFRS 제1115호 문단 70: 어긋남", "사례 FSS-1: 어긋남"]:
        result = crew.run_control_review(package, draft, references=REFS)
        check = next(c for c in result.checks if c.code == "AI_STANDARDS_CONSISTENT")
        assert check.passed is True, conflict
        assert result.standards_feedback[-1] == conflict and "확인되지 않아" in check.message

    # 검색 결과가 없으면 적용하지 않는다: 통과로 두고 피드백도 버린다
    result = crew.run_control_review(package, draft, references=[])
    check = next(c for c in result.checks if c.code == "AI_STANDARDS_CONSISTENT")
    assert check.passed is True and result.standards_feedback == []


def test_accounting_review_revision_input(monkeypatch, package):
    import changhoon_review.crew as crew
    from changhoon_review.models import ControlReviewResult

    if package.evidence_review.status != "Sufficient":
        pytest.skip("자료 부족 패키지는 LLM 없이 보류 의견")
    seen = []
    monkeypatch.setattr(crew, "_run_task", lambda a, t, m, inputs, v=False: seen.append(inputs) or _draft(
        package.case.case_id))
    crew.run_accounting_review(package)
    assert seen[0]["revision_json"] == crew.NO_REVISION

    control = ControlReviewResult(case_id=package.case.case_id, disposition="Pass", checks=[],
                                  standards_feedback=["K-IFRS 제1115호 문단 B83: 요건 대응"],
                                  accountant_handoff_summary="s")
    crew.run_accounting_review(package, revision={"draft": _draft(package.case.case_id), "control": control,
                                                  "references": REFS})
    rev = json.loads(seen[1]["revision_json"])
    assert rev["직전_초안"]["opinion"] == "o" and rev["4번_기준_피드백"] == ["K-IFRS 제1115호 문단 B83: 요건 대응"]
    assert "제1115호" in rev["회계기준_사례_검색_결과"]
