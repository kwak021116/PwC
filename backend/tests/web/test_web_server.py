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
         "quotes": [{"file": "c.pdf", "page": 1, "text": "전체 금액의 3%를 장려금으로 지급한다"}],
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


def test_run_stops_for_human_review_and_resumes_when_every_case_is_decided(client):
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
    ledger = client.get(f"/api/v1/datasets/{ds['dataset_id']}/ledgers", params={"type": "expenses"}).json()
    assert [r["transaction_id"] for r in ledger["items"]] == ["T3"]

    def decide(case_id, decision, key):
        body = {"expected_case_version": 1, "decision": decision, "memo": "확인", "return_stage": None}
        return client.post(f"/api/v1/runs/{run['run_id']}/cases/{case_id}/decisions", json=body,
                           headers={"Idempotency-Key": key})

    ids = list(cases)
    assert decide(ids[0], "Approved", "d0").json()["human_decision"] == "Approved"
    assert decide(ids[0], "Approved", "d0").status_code == 200  # 같은 키는 같은 응답
    assert client.get(f"/api/v1/runs/{run['run_id']}").json()["graph_state"] == "WaitingHuman"  # 아직 남음
    from atech_review.web import runs

    runs.graph.cache_clear()  # 서버를 다시 켠 것처럼: 체크포인트는 SQLite에서 다시 읽는다
    job = decide(ids[1], "Rejected", "d1").json()
    assert job["status"] == "Completed" and client.get(f"/api/v1/jobs/{job['job_id']}").status_code == 200
    for n, cid in enumerate(ids[2:], start=2):
        decide(cid, "Approved", f"d{n}")
    run = wait(client, run["run_id"], lambda r: r["graph_state"] in ("Saved", "Failed"))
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
