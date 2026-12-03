"""사람 검토 항목의 검토의견·후속조치 문장 (graph/notes.py)."""

from types import SimpleNamespace

from atech_review.graph import notes


ITEM = {"id": "1번-미해결-1", "node": "1번", "file": "마감확인.pdf",
        "reason": "기장 상태의 적용 범위 미확정: 기장 상태의 대상 계약·거래처 근거 필요",
        "line": {"description": "본사 UPS 증설 / 당기 추가기록", "amount": 0,
                 "scope_quote": "본사 UPS 증설 / 당기 추가기록 유형자산·감가상각비 반영 0"},
        "agent_reason": "거래 금액 매칭 대신 계약·기간 범위 확인 필요", "suggested_txn_ids": []}


def test_match_item_explains_the_row_reason_and_next_step_without_internal_memo():
    opinion, action = notes.human_note(ITEM, [], [])
    assert "'마감확인.pdf'의 「본사 UPS 증설 / 당기 추가기록」 행" in opinion
    assert "대상 거래처·계약번호가 적혀 있지 않아" in opinion and "확인 필요" not in opinion  # 내부 메모는 뺀다
    assert "연결할 거래를 지정" in action


def test_data_request_item_names_the_missing_document_and_decisive_fact():
    f = SimpleNamespace(assertion="cutoff", summary="두 인수확인서의 검수일이 다르다. (확인할 사실: 유효한 최종본이 확인되면 인식 여부가 결정된다.)",
                        missing_item="양사 확인 최종 인수확인서", judgment_point=None)
    t = SimpleNamespace(txn_id="S-1", counterparty_name="우림자동화", amount=192_000_000)
    opinion, action = notes.human_note({"id": "계약 K", "node": "2번", "review_id": "계약 K",
                                        "reason": "자료요청: 양사 확인 최종 인수확인서"}, [f], [t])
    assert "우림자동화 거래 1건(192,000,000원)의 기간귀속" in opinion and "결론을 정할 사실" in opinion
    assert action.startswith("우림자동화 측에 다음 자료를 요청하세요: 양사 확인 최종 인수확인서")


def test_polish_keeps_the_llm_text_only_when_it_adds_no_new_amount_or_date(monkeypatch):
    import llm_runtime

    draft = notes.human_note(ITEM, [], [])
    monkeypatch.setattr(llm_runtime, "ask_json", lambda *a, **k: ({
        "opinion": "마감확인 문서의 본사 UPS 증설 행은 대상 계약이 적혀 있지 않아 연결하지 못했다.",
        "action": "원문에서 해당 행의 계약을 확인해 연결한다."}, 0.0))
    opinion, action, why = notes.polish(ITEM, [], [], draft)
    assert why is None and opinion.startswith("[마감확인.pdf] 마감확인 문서")  # 파일명이 빠지면 앞에 붙인다
    monkeypatch.setattr(llm_runtime, "ask_json", lambda *a, **k: ({
        "opinion": "감가상각비 1,600,000원이 누락됐다.", "action": "2026-12-31까지 반영한다."}, 0.0))
    opinion, action, why = notes.polish(ITEM, [], [], draft)  # 입력에 없는 금액·날짜 → 초안 유지
    assert (opinion, action) == draft and "1,600,000" in why

    monkeypatch.setattr(llm_runtime, "ask_json", lambda *a, **k: ({  # 파일명을 잘못 옮김
        "opinion": "마감확인확인.pdf의 행을 연결하지 못했다.", "action": "원문을 확인한다."}, 0.0))
    assert notes.polish(ITEM, [], [], draft)[2] and "마감확인확인.pdf" in notes.polish(ITEM, [], [], draft)[2]
    monkeypatch.setattr(llm_runtime, "ask_json", lambda *a, **k: ({  # 입력에 없는 계약번호
        "opinion": "계약 K-9-AM1의 행이다.", "action": "원문을 확인한다."}, 0.0))
    assert "K-9-AM1" in notes.polish(ITEM, [], [], draft)[2]

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(llm_runtime, "ask_json", boom)
    assert notes.polish(ITEM, [], [], draft)[:2] == draft


def test_polish_keeps_the_file_name_when_the_llm_drops_it(monkeypatch):
    import llm_runtime

    draft = notes.human_note(ITEM, [], [])
    monkeypatch.setattr(llm_runtime, "ask_json", lambda *a, **k: ({
        "opinion": "자료에는 본사 UPS 증설 행이 있으나 대상 계약을 확인할 수 없다.", "action": "원문을 확인한다."}, 0.0))
    opinion, _, why = notes.polish(ITEM, [], [], draft)
    assert why is None and opinion.startswith("[마감확인.pdf] ")
