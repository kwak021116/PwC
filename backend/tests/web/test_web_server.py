"""웹 서버: 업로드 → 실행 → 사람 검토 대기 → 결정 → 재개 → 저장 (LLM 없음).

그래프는 실제 것을 쓰고, 0·1·2번 함수만 정해진 결과를 돌려주는 가짜로 바꾼다. 의견 생성은 끈다.
이름·번호·금액은 테스트를 위해 지어낸 값이다.
"""

from __future__ import annotations

import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from atech_review.config import load_yaml
from atech_review.contract_review.agent import review_bundle
from atech_review.contract_review.unit import ReviewUnit
from atech_review.contract_review.run import ContractReviewReport
from atech_review.contract_review_schema import BundleReview, ContractReviewResult
from atech_review.graph import pipeline
from atech_review.intake import IntakeResult
from atech_review.matching.run import MatchingReport
from atech_review.matching_schema import DocumentRef, MatchBasis, MatchingResult, TxnMatch
from atech_review.schema import SourceRef, Transaction

CLOSING = date(2026, 12, 31)
PAGES = {"c.pdf": {1: "제3조 연간 구매금액이 1,000,000원을 초과하면 전체 금액의 3%를 장려금으로 지급한다."},
         "e.pdf": {1: "용역 검수 예정일 미정"}}


def txn(i, amount, ledger="AR", party="거래처A"):
    return Transaction(txn_id=i, ledger=ledger, date=date(2026, 12, 1), counterparty_code=party,
                       counterparty_name=party, amount=amount, source=SourceRef(file="ledger.xlsx", sheet="s", row=6))


TXNS = [txn("T1", 600_000), txn("T2", 700_000), txn("T3", 300_000, "AP", "거래처B")]


def unit(review_id, txns, files):
    docs = [DocumentRef(file_name=f, role="contract" if f == "c.pdf" else "evidence") for f in files]
    return ReviewUnit(review_id=review_id, contract_no=review_id, counterparty_names=[txns[0].counterparty_name],
                      txns=txns, matches={t.txn_id: TxnMatch(txn_id=t.txn_id, ledger=t.ledger, documents=docs,
                                                             status="linked" if len(files) > 1 else "partial",
                                                             basis=[MatchBasis(method="contract_no", detail="x")])
                                          for t in txns},
                      contract_files=[f for f in files if f == "c.pdf"],
                      evidence_files=[f for f in files if f != "c.pdf"])


def step(op, **kw):
    return {"op": op, "txn_ids": [], "factors": [], "a": None, "b": None, "amount": None, "period_from": None,
            "period_to": None} | kw


ISSUE = {"txn_ids": ["T1", "T2"], "assertion": "completeness", "status": "issue", "summary": "장려금 미계상으로 보인다",
         "expected": "장려금 계상", "recorded": "원장에 없음", "decisive_fact": None, "main_entry": "판매장려금 / 미지급금",
         "quotes": [{"file": "c.pdf", "page": 1, "text": "연간 구매금액이 1,000,000원을 초과하면 전체 금액의 3%를 장려금으로 지급한다"}],
         "calc": {"type": "incentive", "txn_ids": ["T1", "T2"], "period_from": None, "period_to": None,
                  "threshold": "1000000", "rate": "0.03", "base": "total", "evidence_amount": None, "source_amount": None},
         "ledger_check": {"ledger": "AR", "counterparty": None, "contract_no": None, "date_from": None, "date_to": None,
                          "amount_min": 39_000, "amount_max": 39_000, "quantity": None, "item_contains": None,
                          "account_contains": None, "memo_contains": None}, "missing_item": None}
GAP = {"txn_ids": ["T3"], "assertion": "cutoff", "status": "insufficient", "summary": "검수일이 없다",
       "expected": None, "recorded": None, "decisive_fact": "검수일이 결산일 뒤면 비용 이연",
       "quotes": [{"file": "e.pdf", "page": 1, "text": "용역 검수 예정일 미정"}], "calc": None, "ledger_check": None,
       "missing_item": "검수확인서"}


def fake_review(*_a, **_k):
    cfg, matching = load_yaml("contract_review.yaml"), MatchingResult(bundles=[], total_transactions=0)
    reviews, adjs = [], []
    for rid, txns, files, finding in [("계약 K-1", TXNS[:2], ["c.pdf"], ISSUE), ("계약 K-2", TXNS[2:], ["e.pdf"], GAP)]:
        answer = {"need_documents": [], "reviewed_txn_ids": [t.txn_id for t in txns], "findings": [finding]}
        findings, a, *_ = review_bundle(unit(rid, txns, files), TXNS, matching, CLOSING, cfg,
                                        lambda *_x, ans=answer: (ans, 0.0), PAGES)
        reviews.append(BundleReview(review_id=rid, counterparty_names=[txns[0].counterparty_name],
                                    txn_ids=[t.txn_id for t in txns], findings=findings))
        adjs += a
    report = ContractReviewReport(units=2)
    return ContractReviewResult(reviews=reviews, adjustments=adjs), report


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ATECH_WEB_DIR", str(tmp_path))
    monkeypatch.setenv("ATECH_WEB_OPINION", "0")
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-used")
    monkeypatch.setattr(pipeline, "run_intake",
                        lambda *_a, **_k: IntakeResult(txns=TXNS, plan=[], reconciliation=[]))
    monkeypatch.setattr(pipeline, "run_matching", lambda *_a, **_k: (
        MatchingResult(bundles=[], total_transactions=0),  # 매칭 결과는 쓰지 않는다 (2번이 가짜)
        MatchingReport(documents=[], code_links=0, ambiguous=1, resolved_by_agent=0,
                       unresolved=[{"file_name": "e.pdf", "reason": "어느 거래인지 구분 정보가 없음",
                                    "suggested_txn_ids": ["T3"]}])))
    monkeypatch.setattr(pipeline, "run_contract_review", fake_review)
    from atech_review.web import app as web_app
    from atech_review.web import runs

    runs.graph.cache_clear()
    with TestClient(web_app.app) as c:
        yield c
    runs.graph.cache_clear()


def wait(client, run_id, until):
    for _ in range(200):
        run = client.get(f"/api/v1/runs/{run_id}").json()
        if until(run):
            return run
        time.sleep(0.05)
    raise AssertionError(f"실행이 끝나지 않음: {run}")


def start(client):
    too_long = client.post("/api/v1/datasets", json={"client_name": "가" * 61, "closing_date": "2026-12-31"})
    assert too_long.status_code in (400, 422)  # 고객사명은 60자까지 (화면 입력칸과 같음)
    ds = client.post("/api/v1/datasets", json={"client_name": "가상회사", "closing_date": "2026-12-31"}).json()
    files = [("files", ("ledger.xlsx", b"PK\x03\x04fake", "application/octet-stream")),
             ("files", ("c.pdf", b"%PDF-1.4 fake", "application/pdf")),
             ("files", ("~$ledger.xlsx", b"PK", "application/octet-stream"))]
    up = client.post(f"/api/v1/datasets/{ds['dataset_id']}/files", files=files,
                     data={"relative_paths": '["ledger.xlsx", "c.pdf", "~$ledger.xlsx"]'}).json()
    assert len(up["accepted"]) == 2 and up["excluded"][0]["name"] == "~$ledger.xlsx"  # 임시 파일은 뺀다
    mf = client.post(f"/api/v1/datasets/{ds['dataset_id']}/manifests", json={"closing_date": "2026-12-31"}).json()
    run = client.post("/api/v1/runs", json={"manifest_id": mf["manifest_id"]}, headers={"Idempotency-Key": "k1"})
    assert run.status_code == 202
    return ds, run.json()


def test_run_stops_for_human_review_and_resumes_when_review_is_closed(client):
    ds, run = start(client)
    run = wait(client, run["run_id"], lambda r: r["status"] != "Running")
    assert run["status"] == "Completed" and run["graph_state"] == "WaitingHuman", run["error"]
    assert [s["status"] for s in run["steps"] if s["key"] == "opinion"] == ["Skipped"]
    cases = {c["case_id"]: c for c in client.get(f"/api/v1/runs/{run['run_id']}/cases").json()["items"]}
    issue = cases["CR001"]  # 의견 생성 Case (의견 생성은 꺼서 사람 검토로)
    assert issue["adjustment_amount_krw"] == 39_000 and issue["status"] == "Review"
    assert [t["transaction_id"] for t in issue["transactions"]] == ["T1", "T2"]
    assert issue["evidence_links"] and issue["allowed_actions"] == ["Approve", "Reject", "CreateRequest"]
    gap = cases["계약 K-2"]  # 2번이 바로 사람에게 넘긴 자료 부족
    assert gap["status"] == "Pending" and gap["missing_items"] == ["검수확인서"]
    assert any(c["case_id"].startswith("1번-미해결") for c in cases.values())
    assert run["counts"]["case_count"] == len(cases)
    c = run["counts"]  # AI가 계약·증빙과 맞춰 본 범위 (가짜 매칭은 묶음이 없어 0건), 조정 후보 비교 기준인 매출 총액
    assert c["checked_transactions"] == 0 and c["total_amount_krw"] == sum(t.amount for t in TXNS)
    assert run["file_roles"] == {}  # 가짜 0·1번은 시트 계획·문서 해석이 없어 분류할 파일이 없음
    assert c["sales_amount_krw"] == sum(t.amount for t in TXNS if t.ledger == "AR") > 0
    ledger = client.get(f"/api/v1/datasets/{ds['dataset_id']}/ledgers", params={"type": "expenses"}).json()
    assert [r["transaction_id"] for r in ledger["items"]] == ["T3"]
    months = client.get(f"/api/v1/runs/{run['run_id']}/monthly").json()["items"]  # 요약의 월별 거래 막대
    assert [m["month"] for m in months] == sorted({str(t.date)[:7] for t in TXNS})
    assert sum(m["sales_krw"] for m in months) == c["sales_amount_krw"]
    assert sum(m["sales_count"] + m["expenses_count"] for m in months) == len(TXNS)
    groups = client.get(f"/api/v1/runs/{run['run_id']}/customers").json()["items"]  # 거래처 집중도
    assert sum(g["count"] for g in groups) == len(TXNS)
    assert [g["amount_krw"] for g in groups] == sorted((g["amount_krw"] for g in groups), reverse=True)
    assert sum(g["amount_krw"] for g in groups if g["ledger_type"] == "sales") == c["sales_amount_krw"]

    # 회계사 단계: 요청을 보내면 자료 대기 (할 일에서 빠짐), 자료를 받으면 다시 할 일
    url = f"/api/v1/runs/{run['run_id']}/cases"
    first = next(iter(cases))
    assert all(c["stage"] == "Todo" for c in cases.values())
    req = client.post("/api/v1/requests", json={"run_id": run["run_id"], "case_id": first,
                                                "expected_case_version": 1, "required_items": ["검수확인서"],
                                                "reason": "확인"}).json()
    assert client.get(f"{url}/{first}").json()["stage"] == "Todo"  # 초안만으로는 그대로
    client.post(f"/api/v1/requests/{req['request_id']}/sent-record", json={"sent_at": "2026-12-31T09:00:00"})
    assert client.get("/api/v1/requests", params={"dataset_id": ds["dataset_id"]}).json()["waiting"] == 1
    assert client.get(f"{url}/{first}").json()["stage"] == "Waiting"
    assert first not in [c["case_id"] for c in client.get(url, params={"stage": "Todo"}).json()["items"]]
    assert client.post(f"{url}/{first}/received").json()["stage"] == "Todo"
    assert client.post(f"{url}/{first}/received").status_code == 409  # 자료 대기가 아니면 받음으로 바꿀 수 없음
    assert client.get("/api/v1/requests", params={"dataset_id": ds["dataset_id"]}).json()["items"][0]["status"] == "Received"
    # 회계사 메모·조정 금액: AI 검토의견·조정 후보는 그대로, 회계사 값은 따로. 완료 뒤엔 고칠 수 없음
    fresh = client.get(f"{url}/CR001").json()
    assert fresh["reviewer_memo"] == "" and fresh["reviewer_adjustment_krw"] == 39_000
    saved = client.put(f"{url}/CR001/review", json={"memo": "회계사 메모", "adjustment_amount_krw": 0}).json()
    assert saved["reviewer_memo"] == "회계사 메모" and saved["reviewer_adjustment_krw"] == 0
    assert saved["review_opinion"] == cases["CR001"]["review_opinion"] and saved["adjustment_amount_krw"] == 39_000
    amounts = [c["transaction_amount_krw"] for c in client.get(url, params={"sort": "amount", "desc": True}).json()["items"]]
    assert amounts == sorted(amounts, reverse=True)
    assert cases["CR001"]["bundle"] == "계약 K-1" and cases["계약 K-2"]["bundle"] == "계약 K-2"
    # 검토 사유: 조정 금액을 냈으면 조정 후보, 1번 매칭이 넘긴 미해결은 연결 확인. 내림차순이면 조정 후보부터
    by_id = {c["case_id"]: c for c in client.get(url, params={"page_size": 100}).json()["items"]}
    assert by_id["CR001"]["reason"] == "Adjust"
    assert all(c["reason"] == "Link" for k, c in by_id.items() if k.startswith("1번-미해결"))
    # 유형: 0·1번 항목은 노드 이름 없이 짧은 이름
    assert all(c["issue"] == "문서와 거래 연결 미확정" for k, c in by_id.items() if k.startswith("1번-미해결"))
    assert not any(c["issue"].startswith(("0번 · ", "1번 · ", "2번 · ", "계약 ")) for c in by_id.values())
    assert client.get(url, params={"sort": "reason", "desc": True}).json()["items"][0]["reason"] == "Adjust"
    assert client.get(url, params={"sort": "progress"}).status_code == 200

    def decide(case_id, decision, key):
        body = {"expected_case_version": 1, "decision": decision, "memo": "확인"}
        return client.post(f"/api/v1/runs/{run['run_id']}/cases/{case_id}/decisions", json=body,
                           headers={"Idempotency-Key": key})

    ids = list(cases)
    assert decide(ids[0], "Approved", "d0").json()["human_decision"] == "Approved"
    assert decide(ids[0], "Approved", "d0").status_code == 200  # 같은 키는 같은 응답
    locked = client.put(f"/api/v1/runs/{run['run_id']}/cases/{ids[0]}/review", json={"memo": "x"})
    assert locked.status_code == 409
    # 플래그: 결과와 따로 저장돼 결정 뒤에도 남고, 떼면 사라진다
    url = f"/api/v1/runs/{run['run_id']}/cases"
    assert client.put(f"{url}/{ids[0]}/flag", json={"flag": "red"}).json()["flag"] == "red"
    assert client.put(f"{url}/{ids[0]}/flag", json={"flag": "blue"}).status_code != 200
    assert client.get(f"{url}/{ids[0]}").json()["flag"] == "red"
    client.put(f"{url}/{ids[0]}/flag", json={"flag": None})
    assert client.get(f"{url}/{ids[0]}").json()["flag"] is None
    assert client.get(f"/api/v1/runs/{run['run_id']}").json()["graph_state"] == "WaitingHuman"  # 아직 남음
    from atech_review.web import runs

    runs.graph.cache_clear()  # 서버를 다시 켠 것처럼: 체크포인트는 SQLite에서 다시 읽는다
    assert decide(ids[1], "Rejected", "d1").json()["human_decision"] == "Rejected"  # 반려도 결정으로만 기록
    close = f"/api/v1/runs/{run['run_id']}/close"
    assert client.post(close).status_code == 409  # 남은 검토가 있으면 마감 안 됨
    for n, cid in enumerate(ids[2:], start=2):
        decide(cid, "Approved", f"d{n}")
    # 결정이 다 모여도 저장은 검토 마감 때
    assert client.get(f"/api/v1/runs/{run['run_id']}").json()["graph_state"] == "WaitingHuman"
    assert client.post(close).json()["graph_state"] == "Saving"
    run = wait(client, run["run_id"], lambda r: r["graph_state"] in ("Saved", "Failed"))
    assert client.post(close).status_code == 409  # 이미 마감
    assert run["graph_state"] == "Saved" and all(s["status"] in ("Completed", "Skipped") for s in run["steps"])
    import json

    hitl = json.loads((runs.store.root() / "runs" / run["run_id"] / "result" / "hitl.json").read_text(encoding="utf-8"))
    assert hitl["decisions"][ids[1]] == "Rejected" and set(hitl["decisions"]) == set(ids)


def test_run_is_refused_without_a_ledger_or_while_another_runs(client):
    ds = client.post("/api/v1/datasets", json={"client_name": "가상회사", "closing_date": "2026-12-31"}).json()
    client.post(f"/api/v1/datasets/{ds['dataset_id']}/files", data={"relative_paths": '["c.pdf"]'},
                files=[("files", ("c.pdf", b"%PDF-1.4 fake", "application/pdf"))])
    mf = client.post(f"/api/v1/datasets/{ds['dataset_id']}/manifests", json={"closing_date": "2026-12-31"}).json()
    r = client.post("/api/v1/runs", json={"manifest_id": mf["manifest_id"]}, headers={"Idempotency-Key": "k9"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "MISSING_REQUIRED_FILES"
    assert client.get("/api/v1/runs/none").json()["error"]["code"] == "NOT_FOUND"


def test_folder_upload_keeps_only_the_file_name(client):
    # 폴더 선택 업로드는 브라우저가 filename에 하위 경로까지 넣어 보낸다
    ds = client.post("/api/v1/datasets", json={"client_name": "가상회사", "closing_date": "2026-12-31"}).json()
    up = client.post(f"/api/v1/datasets/{ds['dataset_id']}/files", data={"relative_paths": '["INPUT/계약서/c.pdf"]'},
                     files=[("files", ("INPUT/계약서/c.pdf", b"%PDF-1.4 fake", "application/pdf"))]).json()
    assert not up["errors"] and up["accepted"][0]["name"] == "c.pdf"
    assert up["accepted"][0]["relative_path"] == "INPUT/계약서/c.pdf"


def test_projects_list_summarizes_each_dataset_newest_work_first(client):
    assert client.get("/api/v1/settings").json() == {"closing_date": "2026-12-31"}
    bad = client.post("/api/v1/datasets", json={"client_name": "가상회사", "closing_date": "2025-12-31"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_CLOSING_DATE"  # 실행 전에 거부
    idle = client.post("/api/v1/datasets", json={"client_name": "빈회사", "closing_date": "2026-12-31"}).json()
    ds, run = start(client)  # 나중에 작업한 프로젝트
    wait(client, run["run_id"], lambda r: r["status"] != "Running")
    items = client.get("/api/v1/datasets").json()["items"]
    assert [p["dataset_id"] for p in items] == [ds["dataset_id"], idle["dataset_id"]]
    assert items[0]["file_count"] == 2 and items[0]["run_count"] == 1
    assert items[0]["latest_run"]["run_id"] == run["run_id"] and "data_dir" not in items[0]["latest_run"]
    assert items[1]["latest_run"] is None and items[1]["file_count"] == 0
    moved = client.patch(f"/api/v1/datasets/{idle['dataset_id']}", json={"archived": True})
    assert moved.status_code == 200 and moved.json()["archived"] is True
    listed = {p["dataset_id"]: p["archived"] for p in client.get("/api/v1/datasets").json()["items"]}
    assert listed == {ds["dataset_id"]: False, idle["dataset_id"]: True}  # 보관해도 목록에는 남는다


def test_adjustment_candidate_comes_from_verified_2번_amounts():
    """조정 후보는 2번이 검증을 마친(done) 금액: 설명 글과 상관없이, 그 검토 단위에서 Case 거래에 걸린 것만 더한다."""
    from types import SimpleNamespace as N

    from atech_review.web.adapter import verified_amount

    adj = [N(review_id="계약 K-1", status="done", amount=80_000_000, txn_ids=["T1"]),
           N(review_id="계약 K-1", status="review", amount=None, txn_ids=["T1"]),  # 검증 엇갈림: 금액 없음
           N(review_id="계약 K-1", status="done", amount=5_000, txn_ids=["T9"]),  # 다른 거래
           N(review_id="계약 K-2", status="done", amount=7, txn_ids=["T1"])]  # 다른 검토 단위
    state = {"review": N(adjustments=adj)}
    assert verified_amount(state, "계약 K-1", {"T1", "T2"}) == 80_000_000
    assert verified_amount(state, "계약 K-3", {"T1"}) is None
    assert verified_amount(state, None, {"T1"}) is None


def test_legacy_normal_case_is_presented_by_final_result_without_rewriting_saved_screening(client):
    from atech_review.web import store

    case = {"case_id": "legacy-normal", "customer_name": "시험 고객사", "status": "Closed",
            "human_decision": "NotRequired", "processing_state": "Completed",
            "control_review": {"disposition": "Pass"}, "issue": "초기 오류 의심",
            "adjustment_amount_krw": None}
    store.put("run", "normal-run", {"status": "Completed"})
    store.put("cases", "normal-run", [case])
    response = client.get("/api/v1/runs/normal-run/cases?sort=reason")
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["issue"] == "정상 종결" and item["reason"] == "Normal" and item["stage"] == "Done"
    assert store.get("cases", "normal-run")[0]["issue"] == "초기 오류 의심"


def test_restart_recovers_a_run_that_reached_review_but_was_not_settled(client):
    """그래프는 사람 검토 대기까지 갔는데 결과 정리 전에 서버가 멈춘 실행은, 재시작 때 실패가 아니라 검토 대기로 살린다."""
    from atech_review.web import runs, store

    _, run = start(client)
    rid = run["run_id"]
    wait(client, rid, lambda r: r["graph_state"] == "WaitingHuman")
    with store.LOCK:  # 결과 정리 전에 멈춘 상태로 되돌린다
        stuck = store.get("run", rid)
        stuck.update(status="Running", graph_state="Running", finished_at=None)
        store.put("run", rid, stuck)
        store.put("cases", rid, None)
    runs.recover()
    after = client.get(f"/api/v1/runs/{rid}").json()
    assert after["status"] == "Completed" and after["graph_state"] == "WaitingHuman"
    assert store.get("cases", rid)


def test_opinion_step_stays_running_until_the_graph_stops_for_review(client):
    """의견 생성 Case 하나가 끝났다고 회계사 검토 대기로 넘어간 것처럼 보이지 않게 한다."""
    from atech_review.web import runs, store

    steps = [{"key": k, "label": label, "role": role, "status": "Queued", "message": "", "attempt": 1}
             for k, label, role in runs.STEPS]
    store.put("run", "run-x", {"run_id": "run-x", "steps": steps})
    for node in ("normalize", "match", "review", "handoff", "opinion", "opinion"):
        runs._step("run-x", node)
    status = {s["key"]: s["status"] for s in store.get("run", "run-x")["steps"]}
    assert status["handoff"] == "Completed" and status["opinion"] == "Running" and status["hitl"] == "Queued"


def test_contracts_with_no_finding_become_read_only_normal_cases():
    """2번이 이상 없다고 본 계약은 정상 종결 Case로 보인다 (결정 불필요). 다른 Case에 든 거래가 있거나,
    적정이 아닌 판정·사람 검토 사유가 있으면 넣지 않는다. AI 선별 거래 수에는 세지 않는다."""
    from atech_review.contract_review_schema import Finding
    from atech_review.matching_schema import ContractBundle
    from atech_review.web import adapter

    def bundle(no, txns):
        c, e = DocumentRef(file_name=f"{no}.pdf", role="contract"), DocumentRef(file_name=f"{no}-e.pdf", role="evidence")
        return ContractBundle(contract_no=no, contract_documents=[c], evidence_documents=[e], transactions=txns,
                              matches=[TxnMatch(txn_id=t.txn_id, ledger=t.ledger, documents=[c, e], status="linked",
                                                basis=[MatchBasis(method="contract_no", detail=f"{no}.pdf: 문서 계약번호 {no}")])
                                       for t in txns])

    t = [txn("T1", 100), txn("T2", 200), txn("T3", 300), txn("T4", 400), txn("T5", 500)]
    ok = Finding(txn_ids=["T2"], assertion="occurrence", status="ok", summary="계약과 증빙이 원장과 맞는다")
    gap = Finding(txn_ids=["T3"], assertion="cutoff", status="insufficient", summary="검수일 없음", missing_item="검수확인서")

    def review(no, txns, findings=(), needs_human=None):
        return BundleReview(review_id=f"계약 {no}", contract_no=no, counterparty_names=["거래처A"],
                            txn_ids=[x.txn_id for x in txns], findings=list(findings), needs_human=needs_human)

    state = {"txns": t,
             "matching": MatchingResult(bundles=[bundle("K-1", t[:1]), bundle("K-2", t[1:2]), bundle("K-3", t[2:3]),
                                                 bundle("K-4", t[3:4]), bundle("K-5", t[4:])], total_transactions=5),
             "review": ContractReviewResult(reviews=[review("K-1", t[:1]), review("K-2", t[1:2], [ok]),
                                                     review("K-3", t[2:3], [gap]),
                                                     review("K-4", t[3:4], needs_human="판단 필요"),
                                                     review("K-5", t[4:])]),
             "packages": [], "agent_results": []}
    queue = [{"id": "1번-미해결-1", "node": "1번", "file": "x.pdf", "reason": "연결 미확정", "suggested_txn_ids": ["T1"]}]
    run = {"run_id": "run-1", "finished_at": None}
    files = [{"file_id": f"f{i}", "name": n} for i, n in enumerate(["K-2.pdf", "K-2-e.pdf"])]
    cases = [adapter.case_dto(i, state, run, files, {}, True) for i in adapter.items(state, queue)]
    by_id = {c["case_id"]: c for c in cases}
    assert set(by_id) == {"1번-미해결-1", "정상-K-2", "정상-K-5"}  # K-1은 다른 Case에 든 거래, K-3·K-4는 적정이 아님
    normal = by_id["정상-K-2"]
    assert normal["status"] == "Closed" and normal["human_decision"] == "NotRequired" and normal["allowed_actions"] == []
    assert adapter.review_reason(normal) == "Normal" and normal["issue"] == "정상 종결"
    assert normal["adjustment_amount_krw"] is None and [r["transaction_id"] for r in normal["transactions"]] == ["T2"]
    assert normal["evidence_summary"] == ["K-2.pdf: 문서 계약번호 K-2"]  # 1번 연결 근거
    assert "계약과 증빙이 원장과 맞는다" in normal["review_opinion"]  # 2번 적정 판정
    assert {link["name"] for link in normal["evidence_links"]} == {"K-2.pdf", "K-2-e.pdf"}
    counts = adapter.counts(state, cases)
    assert counts["selected_transactions"] == 1 and counts["case_count"] == 1  # 정상은 AI 선별에 넣지 않음
    assert (counts["normal_contracts"], counts["normal_transactions"], counts["normal_amount_krw"]) == (2, 2, 700)


def test_delete_project_removes_its_runs_results_and_uploads(client):
    """프로젝트 삭제: 회차·결과·요청·업로드 원본을 모두 지우고, 다른 프로젝트는 그대로. 실행 중이면 거절."""
    from atech_review.web import runs, store

    ds, run = start(client)
    other = client.post("/api/v1/datasets", json={"client_name": "다른회사", "closing_date": "2026-12-31"}).json()
    run = wait(client, run["run_id"], lambda r: r["status"] != "Running")
    files = [f["file_id"] for f in client.get(f"/api/v1/datasets/{ds['dataset_id']}").json()["files"]]
    assert files and all((store.root() / "files" / f).exists() for f in files)
    assert runs.graph().get_state(runs._config(run["run_id"])).values  # 체크포인트가 있음

    assert client.delete(f"/api/v1/datasets/{ds['dataset_id']}").status_code == 204
    assert client.get(f"/api/v1/datasets/{ds['dataset_id']}").status_code == 404
    assert client.get(f"/api/v1/runs/{run['run_id']}").status_code == 404
    assert store.get("cases", run["run_id"]) is None and store.get("ledgers", run["run_id"]) is None
    assert not (store.root() / "runs" / run["run_id"]).exists()
    assert not any((store.root() / "files" / f).exists() for f in files)
    assert not runs.graph().get_state(runs._config(run["run_id"])).values
    listed = [d["dataset_id"] for d in client.get("/api/v1/datasets").json()["items"]]
    assert listed == [other["dataset_id"]]
    assert client.delete(f"/api/v1/datasets/{ds['dataset_id']}").status_code == 404

    busy = {**run, "run_id": "run-busy", "dataset_id": other["dataset_id"], "status": "Running"}
    store.put("run", "run-busy", busy)
    assert client.delete(f"/api/v1/datasets/{other['dataset_id']}").status_code == 409
