"""그래프 결과 → 기존 프론트의 Case DTO. 판정은 바꾸지 않고 형식만 옮긴다 (LLM 없음).

프론트의 Case = 사람 검토 목록의 항목 하나 + 의견 생성을 거친 Case.
| 출처 | Case 내용 |
| --- | --- |
| 의견 생성 Case (`ReviewPackage` + 3·4번 결과) | 거래·근거 인용·계산·의견 |
| 2번이 바로 사람에게 넘긴 검토 단위 (자료 부족·계산 보류) | 거래·판정 요약·근거 인용 |
| 0·1번 항목 (미해결 연결·안 이어진 문서·자료요청 등) | 사유·관련 거래·문서 |
| 2번이 이상 없다고 본 계약 묶음 (위 어디에도 안 든 것, 정상 종결) | 거래·1번 연결 근거·2번 적정 판정과 인용 |
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from ..contract_review_schema import ASSERTION_LABELS, STATUS_LABELS
from ..graph.handoff import HOLD
from ..graph.notes import human_note

ACTIONS = ["Approve", "Reject", "CreateRequest"]


_CASE_VIEW: dict[str, dict] = {}


def _case_views(ids: list[str]) -> dict[str, dict]:
    """표시용: 사례 DB에서 쟁점('회계 쟁점:' 첫 줄)·판단 이유 전문·근거 원문. 저장된 결과에는 없어서 화면에 보일 때 읽는다
    (검색·판정과 무관, 실패하면 빈 값)."""
    todo = [i for i in ids if i not in _CASE_VIEW]
    if todo:
        try:
            import chromadb

            from ..graph.rag import CASE_COLLECTIONS, chroma_dir

            col = chromadb.PersistentClient(path=str(chroma_dir())).get_collection(CASE_COLLECTIONS[0])
            g = col.get(ids=todo, include=["documents", "metadatas"])
            facts = {}
            fg = chromadb.PersistentClient(path=str(chroma_dir())).get_collection(CASE_COLLECTIONS[1]).get(
                ids=todo, include=["documents"])
            for fi, fd in zip(fg["ids"], fg["documents"]):
                _, mark, rest = (fd or "").partition("사실관계와 전제 요약:")
                facts[fi] = rest.strip() if mark else ""
            for i, d, m in zip(g["ids"], g["documents"], g["metadatas"]):
                first = (d or "").split("\n", 1)[0]
                try:
                    p = json.loads((m or {}).get("payload_json") or "{}")
                except ValueError:
                    p = {}
                _CASE_VIEW[i] = {
                    "출처_파일": str((p.get("원문 위치") or {}).get("파일") or "") if isinstance(p.get("원문 위치"), dict) else "",
                    "쟁점": first.removeprefix("회계 쟁점:").strip() if first.startswith("회계 쟁점:") else "",
                    "사실관계_요약": facts.get(i, ""),
                    "판단_이유_전문": p.get("판단 이유") or "",
                    "근거_원문": [{"원문구절": q.get("원문구절") or "", "원문위치": q.get("원문 위치") or ""}
                                 for q in p.get("근거 원문") or [] if isinstance(q, dict) and q.get("원문구절")],
                }
        except Exception:
            pass
    return {i: _CASE_VIEW[i] for i in ids if i in _CASE_VIEW}


def _with_issues(refs: list[dict]) -> list[dict]:
    views = _case_views([r["id"] for r in refs if r.get("type") == "case" and r.get("id")])
    return [{**views[r["id"]], **r} if r.get("type") == "case" and r.get("id") in views else r for r in refs]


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
    # 복수 분개를 더하면 수익 취소·원가 복구 등을 중복 합산한다. 가장 큰 최종 분개를 대표값으로 표시한다.
    if final:
        return max(final, key=lambda c: abs(c.get("result") or 0))
    return (done or calcs or [None])[-1]


def verified_amount(state: dict, review_id: str | None, txn_ids: set[str]) -> int | None:
    """2번 검증 금액 중 가장 큰 최종 분개를 대표값으로 삼는다. 분개 합계·손익 영향은 아니다.
    의견 생성 Case의 조정 후보가 비었을 때만 쓴다 (case_dto). 의견 생성 계산이 "수정 금액"을 정했으면 그것이 우선."""
    review = state.get("review")
    if not review_id or not review:
        return None
    amounts = [a.amount for a in review.adjustments
               if a.review_id == review_id and a.status == "done" and a.amount is not None and set(a.txn_ids) <= txn_ids]
    return max(amounts, key=abs) if amounts else None


def _status(item: dict, queued: bool, decision: str | None) -> str:
    """검토 완료 / 판단 보류(자료가 있어야 결론을 냄, 그래프가 state=hold로 표시) / 검토 필요."""
    if decision or not queued:
        return "Closed"
    return "Pending" if item.get("state") == HOLD else "Review"


# 검토 사유: Case가 목록에 오른 이유. 목록 열과 요약 분류가 같은 말을 쓴다 (docs/회계사-검토-흐름.md)
REASONS = ("Adjust", "Judge", "Data", "Link", "Normal")


NORMAL_PREFIX = "정상-"


def normal_closed(c: dict) -> bool:
    if c["case_id"].startswith(NORMAL_PREFIX):
        return True
    return (c.get("status") == "Closed" and c.get("human_decision") == "NotRequired"
            and c.get("processing_state") == "Completed"
            and (c.get("control_review") or {}).get("disposition") == "Pass")


def review_reason(c: dict) -> str:
    """조정 금액을 냈으면 조정 후보, 자료가 없어 못 봤으면 자료 필요,
    0번 대사·1번 매칭이 넘긴 나머지(미해결·안 이어진 문서·빈 계약)는 연결 확인, 그 밖(2번이 넘김)은 판단 필요."""
    if normal_closed(c):
        return "Normal"
    if c.get("adjustment_amount_krw"):
        return "Adjust"
    if c["case_id"].startswith("1번-자료요청") or c.get("missing_items"):
        return "Data"
    if c["case_id"].startswith(("0번-", "1번-")):
        return "Link"
    return "Judge"


# 유형: 목록·상세 제목 위 한 줄. AI가 쓴 글을 줄이지 않고, 항목 종류(Case ID·노드)로 정해진 이름을 고른다.
# AI 글(1번 미해결 사유, 2번이 넘긴 판단 글)은 상세의 검토 의견·근거에 그대로 남는다
ISSUE_LABELS = {"0번-": "원장 대사 불일치", "1번-미해결": "문서와 거래 연결 미확정",
                "1번-문서-": "거래와 이어지지 않은 문서", "1번-빈계약-": "거래가 없는 계약 (미계상 의심)",
                "2번-판정다름": "계약마다 판정이 다른 거래"}
# 2번이 넘긴 항목은 코드가 붙인 머리말(graph/handoff.py)로 고르고, 머리말 없는 글(needs_human, AI 글)은 한 이름으로
HANDOFF_LABELS = {"자료요청": "자료요청", "판단 필요": "판단 필요", "오류 의심": "오류 의심 · 코드 검증과 엇갈림"}


def issue_label(case_id: str, issue: str, bundle: str | None = None) -> str:
    """저장된 실행에도 쓰도록 저장된 유형 글("<노드> · <사유>" 또는 의견 생성 Case의 "<계약> · <쟁점>")에서
    다시 만든다. 이미 바꾼 값을 다시 넣어도 그대로."""
    label = next((v for k, v in ISSUE_LABELS.items() if case_id.startswith(k)), None)
    if label:
        return label
    node, sep, body = issue.partition(" · ")
    if not sep or not re.fullmatch(r"[0-2]번|의견 생성.*", node):
        node, body = "", issue
    if bundle and body.startswith(f"{bundle} · "):  # 쟁점 이름은 코드가 만듦 (graph/handoff.py perspective)
        return body[len(bundle) + 3:]
    if node == "2번":
        return next((v for k, v in HANDOFF_LABELS.items() if body.startswith(k)), "AI가 판단을 넘김")
    return body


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

    if item.get("normal"):
        return normal_dto(item, state, run, files)
    if package:
        case, evidence, calcs = package["case"], package["evidence_review"], package["calculation"]["results"]
        txns = case["transactions"]
        refs, extra = evidence["references"], []
        issue = case["perspective"]
        opinion = accounting.get("opinion") or "; ".join(f["summary"] for f in case.get("findings", []))
        missing = list(evidence.get("missing_items", []))
        evidence_state = accounting.get("evidence") or evidence["status"]
        selection = case["selection_reason"]
        bundle = (case.get("facts") or {}).get("review_id")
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
        # 항목 종류별 검토의견·후속조치: 그래프가 저장한 문장(LLM 다듬음), 없으면(이전 실행) 코드 초안 (graph/notes.py)
        note = (item["note"]["opinion"], item["note"]["action"]) if item.get("note") else human_note(item, findings, txns)
        if note:
            opinion, accounting = note[0], {**accounting, "action": note[1]}
        missing = list(dict.fromkeys(f.missing_item for f in findings if f.missing_item))
        evidence_state = "Insufficient" if missing else "Not Assessed"
        selection = f"{item.get('node', '')} 사람 검토 항목"
        bundle = item.get("review_id") or (
            "계약 " + cid.removeprefix("1번-빈계약-") if cid.startswith("1번-빈계약-") else None)

    issue = issue_label(cid, issue, bundle)
    rows = [transaction(t, files) for t in txns]
    primary = _primary(calcs)
    control = agent.get("control_review") or {}
    rework = agent.get("processing_state") in {"Rework", "Failed"} or control.get("disposition") == "Rework"
    final = primary if primary and primary.get("status") == "Completed" and "수정 금액" in (primary.get("explanation") or "") else None
    # 조정 후보: 의견 생성 계산이 정한 수정 금액, 없으면 2번 검증 금액 (의견 생성 Case만. 2번이 사람에게 넘긴 항목은
    # 코드 검증과 엇갈려 넘어온 것이라 금액을 붙이지 않는다. 같은 거래의 의견 생성 Case와 겹쳐 두 번 세지 않게)
    verified = verified_amount(state, bundle, {r["transaction_id"] for r in rows}) if package else None
    provisional = final["result"] if final else verified
    # 재작업·자료 부족은 검산 전 잠정액을 조정 후보 합계에 넣지 않는다.
    auto_closed = accounting.get("status") == "Closed" and not decision
    blocked = auto_closed or rework or bool(missing) or evidence_state == "Insufficient" or (package and package["calculation"].get("status") != "Completed")
    actions = ACTIONS if queued and not decision and waiting else []
    if agent.get("allowed_actions") is not None:
        actions = [a for a in actions if a in agent["allowed_actions"]]
    if agent.get("processing_state") == "Failed":
        actions = [a for a in actions if a == "CreateRequest"]
    first = rows[0] if rows else {}
    parties = list(dict.fromkeys(r["customer_name"] for r in rows if r["customer_name"]))
    if len(parties) > 1:  # 여러 거래처에 걸친 항목 (예: 문서 없는 거래 전체)
        first = {"customer_code": None, "customer_name": f"{parties[0]} 외 {len(parties) - 1}곳"}
    elif not rows and extra:
        first = {"customer_code": None, "customer_name": extra[0]}
    status = _status(item, queued, decision)
    return {
        "run_id": run["run_id"], "case_id": cid, "case_version": 1, "bundle": bundle,
        "customer_code": first.get("customer_code"), "customer_name": first.get("customer_name") or "-",
        "issue": "정상 종결" if auto_closed and not rework and control.get("disposition") == "Pass" else issue,
        "screening_issue": issue, "accounting_issue": accounting.get("issue"),
        "transaction_amount_krw": sum(r["amount_krw"] for r in rows),
        "adjustment_amount_krw": None if blocked else provisional,
        "provisional_adjustment_amount_krw": provisional,
        "risk": accounting.get("risk") or "Not Assessed", "evidence": evidence_state, "status": status,
        "human_decision": decision or ("Awaiting" if queued else "NotRequired"),
        "processing_state": agent.get("processing_state", "WaitingHuman") if queued and not decision else "Completed",
        "linked_transaction_count": len(rows), "evidence_summary": [reason] if reason else [],
        "evidence_links": _links(refs, files, extra),
        "allowed_actions": actions,
        "action": accounting.get("action") or (f"회계사 검토: {reason}" if reason else "결과를 확인하세요."),
        "review_opinion": opinion or "-", "selection_reason": selection, "missing_items": missing,
        "transactions": rows,
        "calculation": {**primary, "status": primary.get("status")} if primary else None,
        "calculations": calcs, "timeline": [],
        "control_checks": (agent.get("control_review") or {}).get("checks", []),
        "control_review": agent.get("control_review"),
        "finding_assessments": accounting.get("finding_assessments", []),
        # RAG 회계기준·공개 사례 근거와 4번의 기준 피드백 (판단 근거 탭)
        "rag_references": _with_issues(agent.get("references") or []),
        "standards_feedback": control.get("standards_feedback", []),
        "revisions": agent.get("revisions", 0),
        # 다시 쓴 이유 (수정 요청 / 기준 피드백). 회차별 초안·4번 결과는 revision_history에 그대로 남는다
        "revision_reasons": list(dict.fromkeys(r for h in agent.get("revision_history") or [] for r in h.get("reasons", []))),
        "human_review": agent.get("human_review"),
        "version_history": [{"case_version": 1, "created_at": run.get("finished_at"), "reason": "전체 검토",
                             "human_decision": decision or ("Awaiting" if queued else "NotRequired")}],
    }


def normal_dto(item: dict, state: dict, run: dict, files: list[dict]) -> dict:
    """2번이 이상 없다고 본 계약 묶음 → 정상 종결 Case (회계사 결정 불필요, 읽기 전용).
    근거: 1번이 거래와 계약·증빙을 이은 이유, 2번의 적정 판정과 인용."""
    unit, bundle = item["normal"], item.get("bundle")
    by_id = {t.txn_id: t for t in state.get("txns", [])}
    rows = [transaction(by_id[i], files) for i in unit.txn_ids if i in by_id]
    ok = [f for f in unit.findings if f.status == "ok"]
    # 계약 근거(계약번호)를 앞에, 그다음 증빙 근거
    basis = sorted(dict.fromkeys((b.method != "contract_no", b.detail) for m in (bundle.matches if bundle else [])
                                 for b in m.basis))
    basis = list(dict.fromkeys(detail for _, detail in basis))
    docs = [d.file_name for d in [*bundle.contract_documents, *bundle.evidence_documents, *bundle.other_documents]] \
        if bundle else list(unit.documents)
    parties = list(dict.fromkeys(r["customer_name"] for r in rows if r["customer_name"]))
    opinion = "계약서·증빙과 대조한 결과 수정할 사항이 없다." + (
        " " + " ".join(f.summary for f in ok) if ok else "")
    links = _links(_finding_refs(item["id"], ok), files, docs)
    for link in links:
        if not link["references"]:
            link["link_reason"] = "계약 묶음의 계약서·증빙"
    return {
        "run_id": run["run_id"], "case_id": item["id"], "case_version": 1, "bundle": unit.review_id,
        "customer_code": rows[0]["customer_code"] if len(parties) == 1 else None,
        "customer_name": parties[0] if len(parties) == 1 else
        (f"{parties[0]} 외 {len(parties) - 1}곳" if parties else "-"),
        "issue": "정상 종결", "screening_issue": "정상 종결", "accounting_issue": None,
        "transaction_amount_krw": sum(r["amount_krw"] for r in rows),
        "adjustment_amount_krw": None, "provisional_adjustment_amount_krw": None,
        "risk": "Low", "evidence": "Sufficient", "status": "Closed",
        "human_decision": "NotRequired", "processing_state": "Completed",
        "linked_transaction_count": len(rows), "evidence_summary": basis[:8],
        "evidence_links": links, "allowed_actions": [],
        "action": "회계사 조치 없음. 필요하면 연결 근거와 원본을 확인한다.",
        "review_opinion": opinion, "selection_reason": "2번 검토에서 이상 없음", "missing_items": [],
        "transactions": rows, "calculation": None, "calculations": [], "timeline": [],
        "control_checks": [], "control_review": None, "finding_assessments": [], "rag_references": [],
        "standards_feedback": [], "revisions": 0, "revision_reasons": [], "human_review": None,
        "normal": True,
        "version_history": [{"case_version": 1, "created_at": run.get("finished_at"), "reason": "전체 검토",
                             "human_decision": "NotRequired"}],
    }


def _item_txns(item: dict) -> set[str]:
    p = item.get("package")
    return {*(item.get("txn_ids") or []), *(item.get("suggested_txn_ids") or []),
            *([item["txn_id"]] if item.get("txn_id") else []), *((p or {}).get("case", {}).get("txn_ids") or [])}


def normal_items(state: dict, taken: set[str]) -> list[dict]:
    """2번이 이상 없다고 본 계약 묶음: 판정이 모두 적정이거나 없고, 사람에게 넘기지 않았고,
    거래가 다른 Case(사람 검토·의견 생성)에 하나도 안 든 것. 계약서 없이 증빙만 본 단위는 넣지 않는다."""
    review, matching = state.get("review"), state.get("matching")
    bundles = {b.contract_no: b for b in (matching.bundles if matching else [])}
    return [{"id": f"{NORMAL_PREFIX}{u.contract_no}", "queued": False, "normal": u,
             "bundle": bundles.get(u.contract_no), "reason": ""}
            for u in (review.reviews if review else [])
            if u.contract_no and not u.needs_human and all(f.status == "ok" for f in u.findings)
            and not set(u.txn_ids) & taken]


def items(state: dict, queue: list[dict]) -> list[dict]:
    """사람 검토 목록 + 통과한 의견 생성 Case (목록에 없음) + 정상 종결 계약 → Case 항목."""
    packages = {p["case"]["case_id"]: p for p in state.get("packages", [])}
    agents = {r["case_id"]: r for r in state.get("agent_results", [])}
    out = [{**q, "queued": True, "package": packages.get(q["id"]), "agent": agents.get(q["id"])} for q in queue]
    seen = {q["id"] for q in queue}
    out += [{"id": cid, "queued": False, "package": p, "agent": agents.get(cid), "reason": ""}
            for cid, p in packages.items() if cid not in seen]
    taken = {t for i in out for t in _item_txns(i)}
    return out + normal_items(state, taken)


def file_roles(state: dict) -> dict[str, str]:
    """파일 이름 → 분류. 엑셀은 0번 시트 역할(매출원장·비용원장·대사), PDF는 1번 문서 종류(계약서·증빙·정책).
    한 파일에 시트가 여럿이면 원장 역할을 앞세운다. 분석이 정하지 못한 파일은 빠진다 (화면에서 기타)."""
    order = ["sales_ledger", "expense_ledger", "reconciliation", "unused"]
    roles: dict[str, str] = {}
    intake = _dump(state.get("intake")) or {}
    for p in intake.get("plan", []):
        name = _nfc(str(p["file"]).replace("\\", "/").rsplit("/", 1)[-1])
        if name not in roles or order.index(p["role"]) < order.index(roles[name]):
            roles[name] = p["role"]
    report = _dump(state.get("matching_report")) or {}
    for d in report.get("documents", []):
        roles[_nfc(str(d["file_name"]).replace("\\", "/").rsplit("/", 1)[-1])] = d["kind"]
    return roles


def coverage(state: dict) -> dict:
    """AI가 계약·증빙과 대조한 범위 (1번 매칭 기준). 계약 묶음에 든 거래만 2번이 계약과 맞춰 봤다.
    묶음 밖은 증빙이 없거나(자료요청) 계약서 없이 증빙만 있는 거래. 매출 총액은 조정 후보의 비교 기준."""
    txns = [_dump(t) for t in state.get("txns", [])]
    amount = {t["txn_id"]: t["amount"] for t in txns}
    m = _dump(state.get("matching")) or {}
    checked = {t["txn_id"] for b in m.get("bundles", []) for t in b["transactions"]}
    no_contract = {x["txn_id"] for x in m.get("unbundled", [])} - checked
    no_evidence = {x["txn_id"] for x in m.get("data_requests", [])} - checked
    total = lambda ids: sum(amount.get(i, 0) for i in ids)  # noqa: E731
    return {"checked_transactions": len(checked), "checked_amount_krw": total(checked),
            "no_contract_transactions": len(no_contract), "no_contract_amount_krw": total(no_contract),
            "no_evidence_transactions": len(no_evidence), "no_evidence_amount_krw": total(no_evidence),
            "total_amount_krw": sum(amount.values()),
            "sales_amount_krw": sum(t["amount"] for t in txns if t.get("ledger") == "AR")}


def counts(state: dict, cases: list[dict]) -> dict:
    """AI 선별(Case에 담긴 거래)에는 정상 종결 계약을 넣지 않는다. 정상은 따로 센다."""
    normal = [c for c in cases if c.get("normal")]
    cases = [c for c in cases if not c.get("normal")]
    total = len(state.get("txns", []))
    selected = {t["transaction_id"] for c in cases for t in c["transactions"]}
    return {**coverage(state), "total_transactions": total, "selected_transactions": len(selected),
            "not_selected_transactions": total - len(selected), "unresolved_transactions": 0,
            "case_count": len(cases), "review": sum(c["status"] == "Review" for c in cases),
            "pending": sum(c["status"] == "Pending" for c in cases),
            "closed": sum(c["status"] == "Closed" for c in cases), "failed_cases": 0,
            "normal_contracts": len(normal),
            "normal_transactions": len({t["transaction_id"] for c in normal for t in c["transactions"]}),
            "normal_amount_krw": sum(c["transaction_amount_krw"] for c in normal)}
