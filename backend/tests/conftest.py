import pytest


@pytest.fixture(autouse=True)
def _rag_off(monkeypatch):
    """자동 테스트는 RAG 서버를 띄우지 않는다(벡터DB·API 호출 없음). RAG 연결 테스트는 따로 켠다."""
    monkeypatch.setenv("ATECH_RAG", "0")
    monkeypatch.setenv("ATECH_NOTE_LLM", "0")  # 사람 검토 문장 다듬기(LLM)도 끈다
