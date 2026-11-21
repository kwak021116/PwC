"""그래프 결과 → 기존 프론트의 Case DTO. 판정은 바꾸지 않고 형식만 옮긴다 (LLM 없음).

프론트의 Case = 사람 검토 목록의 항목 하나 + 의견 생성을 거친 Case.
| 출처 | Case 내용 |
| --- | --- |
| 의견 생성 Case (`ReviewPackage` + 3·4번 결과) | 거래·근거 인용·계산·의견 |
| 2번이 바로 사람에게 넘긴 검토 단위 (자료 부족·계산 보류) | 거래·판정 요약·근거 인용 |
| 0·1번 항목 (미해결 연결·안 이어진 문서·자료요청 등) | 사유·관련 거래·문서 |
"""

from __future__ import annotations

import unicodedata
from typing import Any

from ..contract_review_schema import ASSERTION_LABELS, STATUS_LABELS
from ..graph.handoff import HOLD

ACTIONS = ["Approve", "Reject", "CreateRequest"]


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def file_id(files: list[dict], name: str | None) -> str | None:
    name = _nfc(name or "")
    return next((f["file_id"] for f in files if _nfc(f["name"]) == name), None)


def _dump(x: Any) -> Any:
    return x.model_dump(mode="json") if hasattr(x, "model_dump") else x


def transaction(t: Any, files: list[dict]) -> dict:
    t = _dump(t)
    source = t.get("source") or {}
    return {
        "transaction_id": t["txn_id"], "ledger_type": "sales" if t.get("ledger") == "AR" else "expenses",
        "date": t["date"], "customer_code": t.get("counterparty_code"), "customer_name": t.get("counterparty_name"),
        "account": t.get("account_name"), "item": t.get("item_name"), "amount_krw": t["amount"],
        "shipment_date": t.get("ship_date"), "source": {**source, "file_id": file_id(files, source.get("file"))},
    }


def _links(refs: list[dict], files: list[dict], extra_files: list[str] = ()) -> list[dict]:
    """근거 인용을 문서별로 묶는다. 인용이 없는 관련 문서(1번 항목)는 문서만."""
    links: dict[str, dict] = {}
    for ref in refs:
        fid = file_id(files, ref["filename"])
        file = next((f for f in files if f["file_id"] == fid), None)
        if file:
            links.setdefault(fid, {**file, "references": [], "link_reason": "판정 근거로 인용된 자료"})["references"] \
                .append(ref)
    for name in extra_files:
        fid = file_id(files, name)
        file = next((f for f in files if f["file_id"] == fid), None)
        if file and fid not in links:
            links[fid] = {**file, "references": [], "link_reason": "사람 검토 항목의 관련 자료"}
    return list(links.values())


def _finding_refs(case_id: str, findings: list[Any]) -> list[dict]:
    refs = []
    for f in findings:
        f = _dump(f)
        for q in f.get("evidence") or []:
            refs.append({"reference_id": f"{case_id}:E{len(refs) + 1:02d}", "filename": q["file_name"],
                         "page_number": q.get("page"), "quote": q["text"],
                         "summary": f"{ASSERTION_LABELS[f['assertion']]} {STATUS_LABELS[f['status']]} 근거"})
    return refs


def _primary(calcs: list[dict]) -> dict | None:
    final = [c for c in calcs if c.get("status") == "Completed" and "수정 금액" in (c.get("explanation") or "")]
    done = [c for c in calcs if c.get("status") == "Completed"]
    return (final or done or calcs or [None])[-1]


def _status(item: dict, queued: bool, decision: str | None) -> str:
    """검토 완료 / 판단 보류(자료가 있어야 결론을 냄, 그래프가 state=hold로 표시) / 검토 필요."""
    if decision or not queued:
        return "Closed"
    return "Pending" if item.get("state") == HOLD else "Review"


def case_dto(item: dict, state: dict, run: dict, files: list[dict], decisions: dict[str, Any],
             waiting: bool) -> dict:
    """item: {"id", "node", "reason", ...} (사람 검토 목록 항목) 또는 {"id", "package"} (통과한 의견 생성 Case)."""
    cid, reason = item["id"], item.get("reason", "")
    queued = item.get("queued", True)
    decision = (decisions.get(cid) or {}).get("decision") if isinstance(decisions.get(cid), dict) \
        else decisions.get(cid)
    package = item.get("package")
    agent = item.get("agent") or {}
    accounting = agent.get("accounting_review") or {}
    by_id = {t.txn_id: t for t in state.get("txns", [])}

    if package:
        case, evidence, calcs = package["case"], package["evidence_review"], package["calculation"]["results"]
        txns = case["transactions"]
        refs, extra = evidence["references"], []
        issue = case["perspective"]
        opinion = accounting.get("opinion") or "; ".join(f["summary"] for f in case.get("findings", []))
        missing = list(evidence.get("missing_items", []))
        evidence_state = accounting.get("evidence") or evidence["status"]
        selection = case["selection_reason"]
    else:
        unit = next((r for r in (state["review"].reviews if state.get("review") else [])
                     if r.review_id == item.get("review_id")), None)
        findings = [f for f in (unit.findings if unit else []) if f.status != "ok"]
        ids = item.get("txn_ids") or item.get("suggested_txn_ids") or ([item["txn_id"]] if item.get("txn_id") else [])
        txns = [by_id[i] for i in ids if i in by_id]
        refs, calcs = _finding_refs(cid, findings), []
        extra = [x for x in [item.get("file"), *item.get("files", [])] if x]
        issue = f"{item.get('node', '')} · {reason}"[:120]
        opinion = "; ".join(f.summary for f in findings) or reason
        missing = list(dict.fromkeys(f.missing_item for f in findings if f.missing_item))
        evidence_state = "Insufficient" if missing else "Not Assessed"
        selection = f"{item.get('node', '')} 사람 검토 항목"

    rows = [transaction(t, files) for t in txns]
    primary = _primary(calcs)
    final = primary if primary and "수정 금액" in (primary.get("explanation") or "") else None
    first = rows[0] if rows else {}
    parties = list(dict.fromkeys(r["customer_name"] for r in rows if r["customer_name"]))
    if len(parties) > 1:  # 여러 거래처에 걸친 항목 (예: 문서 없는 거래 전체)
        first = {"customer_code": None, "customer_name": f"{parties[0]} 외 {len(parties) - 1}곳"}
    elif not rows and extra:
        first = {"customer_code": None, "customer_name": extra[0]}
    status = _status(item, queued, decision)
    return {
        "run_id": run["run_id"], "case_id": cid, "case_version": 1,
        "customer_code": first.get("customer_code"), "customer_name": first.get("customer_name") or "-",
        "issue": issue, "accounting_issue": accounting.get("issue"),
        "transaction_amount_krw": sum(r["amount_krw"] for r in rows),
        "adjustment_amount_krw": final["result"] if final else None,
        "risk": accounting.get("risk") or "Not Assessed", "evidence": evidence_state, "status": status,
        "human_decision": decision or ("Awaiting" if queued else "NotRequired"),
        "processing_state": "WaitingHuman" if queued and not decision else "Completed",
        "linked_transaction_count": len(rows), "evidence_summary": [reason] if reason else [],
        "evidence_links": _links(refs, files, extra),
        "allowed_actions": ACTIONS if queued and not decision and waiting else [],
        "action": accounting.get("action") or (f"회계사 검토: {reason}" if reason else "결과를 확인하세요."),
        "review_opinion": opinion or "-", "selection_reason": selection, "missing_items": missing,
        "transactions": rows,
        "calculation": {**primary, "status": primary.get("status")} if primary else None,
        "calculations": calcs, "timeline": [],
        "control_checks": (agent.get("control_review") or {}).get("checks", []),
        "control_review": agent.get("control_review"),
        "finding_assessments": accounting.get("finding_assessments", []),
        "human_review": agent.get("human_review"),
        "version_history": [{"case_version": 1, "created_at": run.get("finished_at"), "reason": "전체 검토",
                             "human_decision": decision or ("Awaiting" if queued else "NotRequired")}],
    }


def items(state: dict, queue: list[dict]) -> list[dict]:
    """사람 검토 목록 + 통과한 의견 생성 Case (목록에 없음) → Case 항목."""
    packages = {p["case"]["case_id"]: p for p in state.get("packages", [])}
    agents = {r["case_id"]: r for r in state.get("agent_results", [])}
    out = [{**q, "queued": True, "package": packages.get(q["id"]), "agent": agents.get(q["id"])} for q in queue]
    seen = {q["id"] for q in queue}
    out += [{"id": cid, "queued": False, "package": p, "agent": agents.get(cid), "reason": ""}
            for cid, p in packages.items() if cid not in seen]
    return out


def counts(state: dict, cases: list[dict]) -> dict:
    total = len(state.get("txns", []))
    selected = {t["transaction_id"] for c in cases for t in c["transactions"]}
    return {"total_transactions": total, "selected_transactions": len(selected),
            "not_selected_transactions": total - len(selected), "unresolved_transactions": 0,
            "case_count": len(cases), "review": sum(c["status"] == "Review" for c in cases),
            "pending": sum(c["status"] == "Pending" for c in cases),
            "closed": sum(c["status"] == "Closed" for c in cases), "failed_cases": 0}
