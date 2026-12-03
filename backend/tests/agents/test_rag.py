"""retrieve 노드의 RAG(graph/rag.py). 벡터DB·API 없이 쿼리 조립, 판정 반영, 실패 처리를 확인한다."""

import json
from pathlib import Path

import numpy as np
import pytest

PACKAGE = Path(__file__).parent / "fixtures" / "rag_package_CR003.json"


@pytest.fixture
def package():
    return json.loads(PACKAGE.read_text(encoding="utf-8"))


def test_build_query_uses_stage2_fields_and_contract_terms(package):
    from atech_review.graph import rag

    q = rag.build_query(package)
    assert q.startswith("회계 쟁점: 기간귀속 / 회사 처리 계정 매출·매출채권 / 계약 조건:")
    assert "서명으로 최종 인수가 완료된다" in q and "시험용 보관" not in q  # 계약서 문구만 (인수확인서 사실 제외)
    # 전표·마감 문서 인용(회사 기록)과 2번 결론·금액은 넣지 않는다
    assert "T-0001" not in q and "360,000,000" not in q and "이연해야" not in q


@pytest.fixture
def fake_index(monkeypatch):
    """조항 3개(IE 하나 포함)와 사례 컬렉션 4개(같은 사례 3개)를 가진 가짜 색인. 쿼리 벡터는 [1, 0]."""
    from atech_review.graph import rag

    E = np.array([[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]], dtype=np.float32)
    clauses = (["c1", "c2", "c3"], [{"기준서": "1115", "문단범위": "IE1", "부분": "IE", "소제목": "예시"},
                                   {"기준서": "1115", "문단범위": "B83~B86", "부분": "B", "소제목": "고객의 인수"},
                                   {"기준서": "1016", "문단범위": "7", "부분": "본문", "소제목": "인식"}],
               ["h\nIE 본문", "h\nB83 본문", "h\n1016 본문"], E)
    meta = lambda t: {"검색대상": "포함", "제목": t, "자료유형": "D 지적사례",  # noqa: E731
                      "payload_json": json.dumps({"출처의 결론": t + " 결론"})}
    cases = (["FSS-1", "FSS-2", "FSS-3"], [meta("가"), meta("나"), meta("다")], ["", "", ""], E)
    index = {rag.CLAUSE_COLLECTION: clauses, **{n: cases for n in rag.CASE_COLLECTIONS}}
    monkeypatch.setattr(rag, "_load", lambda name: index[name])
    monkeypatch.setattr(rag, "_embed", lambda text: np.array([1.0, 0.0], dtype=np.float32))
    monkeypatch.setattr(rag, "_excluded", lambda: {"FSS-3"})
    # 3번 초안이 없을 때 사례 검색어를 만드는 LLM 호출 (자동 테스트는 API를 부르지 않는다)
    monkeypatch.setattr(rag, "search_issue_of", lambda package, query: "2번 판정으로 만든 쟁점 ~인지")
    monkeypatch.setenv("ATECH_RAG", "1")  # 자동 테스트는 기본으로 꺼 두므로(conftest) 이 테스트에서만 켠다
    return rag


def test_search_ranks_body_clauses_and_skips_excluded(fake_index):
    clauses, cases = fake_index.search("q")
    assert [c["문단범위"] for c in clauses] == ["B83~B86", "7"]  # IE는 빼고 거리 순
    assert [c["id"] for c in cases] == ["FSS-1", "FSS-2"] and cases[0]["결론"] == "가 결론"


def test_retrieve_applies_one_judgment(fake_index, package, monkeypatch):
    seen = {}

    def judge(query, issue, clauses, cases, role=None):
        seen.update(query=query, issue=issue, n=(len(clauses), len(cases)))
        return {"K1115:B83~B86": ("direct", "인수 조건"), "K1016:7": ("irrelevant", "무관"),
                "FSS-1": ("reference", "같은 주제"), "FSS-2": ("direct", "같은 구조")}

    monkeypatch.setattr(fake_index, "judge", judge)
    refs = fake_index.retrieve(package, {"issue": "고객 인수 전 매출 인식"})
    assert seen["issue"] == "고객 인수 전 매출 인식" and seen["n"] == (2, 2)
    assert [(r["type"], r.get("판정")) for r in refs[:-1]] == [("clause", "직접"), ("case", "직접"), ("case", "참고")]
    assert refs[-1]["judged"] and refs[-1]["direct_case_found"] and refs[-1]["query"] == seen["query"]


def test_retrieve_failures_do_not_raise(fake_index, package, monkeypatch):
    monkeypatch.setattr(fake_index, "judge", lambda *a: (_ for _ in ()).throw(RuntimeError("예산 소진")))
    refs = fake_index.retrieve(package, None)
    assert {r["판정"] for r in refs[:-1]} == {"검색"} and "예산 소진" in refs[-1]["note"]

    monkeypatch.setattr(fake_index, "search", lambda *a: (_ for _ in ()).throw(FileNotFoundError("벡터DB 없음")))
    refs = fake_index.retrieve(package, None)
    assert len(refs) == 1 and "벡터DB 없음" in refs[0]["error"]

    monkeypatch.setenv("ATECH_RAG", "0")
    assert fake_index.retrieve(package, None) == []


def test_case_search_uses_search_issue(fake_index, package, monkeypatch):
    """사례는 3번의 검색용 쟁점 문장으로, 조항은 구조화 쿼리로 찾는다(가짜 임베딩: 쟁점 문장 → [0, 1])."""
    monkeypatch.setattr(fake_index, "_embed", lambda text: np.array(
        [0.0, 1.0] if "~인지" in text else [1.0, 0.0], dtype=np.float32))
    clauses, cases = fake_index.search("구조화 쿼리", "회계 쟁점: 최종 인수 전 매출 인식 ~인지")
    assert [c["문단범위"] for c in clauses] == ["B83~B86", "7"]  # 조항은 구조화 쿼리 기준 그대로
    assert [c["id"] for c in cases] == ["FSS-2", "FSS-1"]  # 사례는 쟁점 문장에 가까운 순 (FSS-3은 제외 목록)
    seen = {}
    monkeypatch.setattr(fake_index, "search", lambda q, cq=None: seen.update(cq=cq) or ([], []))
    monkeypatch.setattr(fake_index, "judge", lambda *a: {})
    fake_index.retrieve(package, {"issue": "i", "search_issue": "최종 인수 전 매출 인식 ~인지"})
    assert seen["cq"] == "회계 쟁점: 최종 인수 전 매출 인식 ~인지"
    fake_index.retrieve(package)  # 3번보다 먼저 검색: 2번 판정으로 쟁점 문장을 만든다
    assert seen["cq"] == "회계 쟁점: 2번 판정으로 만든 쟁점 ~인지"

    def fail(package, query):
        raise RuntimeError("x")

    monkeypatch.setattr(fake_index, "search_issue_of", fail)
    out = fake_index.retrieve(package)  # 쟁점 문장을 못 만들면 조항 검색어로 사례도 찾고 이유를 남긴다
    assert seen["cq"] is None and "쟁점 문장 생성 실패" in out[-1]["note"]


def test_retrieve_node_searches_from_the_package_before_the_draft(monkeypatch):
    """검색은 3번보다 먼저 한 번만 한다 (수정 루프는 retrieve로 돌아오지 않는다)."""
    from atech_review.graph import opinion, rag

    calls = []
    monkeypatch.setattr(rag, "retrieve", lambda package, draft=None: calls.append(draft) or [{"type": "summary"}])
    assert opinion.retrieve_node({"package": {}}) == {"references": [{"type": "summary"}]}
    assert calls == [None]


def test_company_role_comes_from_the_ledger_of_the_case_transactions():
    from atech_review.graph.rag import company_role
    sale = {"case": {"transactions": [{"ledger": "AR"}, {"ledger": "AR"}]}}
    buy = {"case": {"transactions": [{"ledger": "AP"}]}}
    mixed = {"case": {"transactions": [{"ledger": "AR"}, {"ledger": "AP"}]}}
    assert "파는 쪽" in company_role(sale) and "사는 쪽" in company_role(buy) and company_role(mixed) is None
