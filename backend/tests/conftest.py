import pytest


@pytest.fixture(autouse=True)
def _rag_off(monkeypatch):
    """자동 테스트는 RAG 서버를 띄우지 않는다(벡터DB·API 호출 없음). RAG 연결 테스트는 따로 켠다."""
    monkeypatch.setenv("ATECH_RAG", "0")
