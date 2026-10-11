"""Translate teammate results to the existing frontend contract without changing judgments."""

import json
import unicodedata
from pathlib import Path


def file_id(files, name):
    name = unicodedata.normalize("NFC", name)
    return next((f["file_id"] for f in files if f["name"] == name), None)


def transaction(t, files):
    return {
        "transaction_id": t["txn_id"],
        "ledger_type": "sales" if t.get("ledger") == "AR" else "expenses",
        "date": t["date"],
        "customer_code": t.get("counterparty_code"),
        "customer_name": t["counterparty_name"],
        "account": t.get("account_name"),
        "item": t.get("item_name"),
        "amount_krw": t["amount"],
        "shipment_date": t.get("ship_date"),
        "source": {**t["source"], "file_id": file_id(files, t["source"]["file"])},
    }


def dataset_values(bundle, dataset):
    fin = bundle["financials"]
    year = str(int(dataset["closing_date"][:4]))
    prior = str(int(year) - 1)
    source = {
        "file_id": file_id(dataset["files"], fin["source_file"]),
        "file": fin["source_file"],
    }
    return {
        "ledger_counts": {
            "sales": len(bundle["sales"]),
            "expenses": len(bundle["expenses"]),
        },
        "financial_summary": [
            {
                "metric": k,
                "unit": "ratio" if "률" in k or "비중" in k else "KRW",
                "current_year": int(year),
                "prior_year": int(prior),
                "current_value": v.get(year),
                "prior_value": v.get(prior),
                "source": {**source, "sheet": "재무요약"},
            }
            for k, v in fin["items"].items()
            if year in v
        ],
        "monthly_sales": [
            {
                "month": int(k.replace("월", "")),
                "current_year": int(year),
                "prior_year": int(prior),
                "current_amount_krw": v.get(year),
                "prior_amount_krw": v.get(prior),
                "source": {**source, "sheet": "월별매출"},
            }
            for k, v in fin["monthly_sales"].items()
            if year in v
        ],
        "reconciliation": bundle["reconciliation"],
    }


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_bundle(path):
    from atech_review.schema import NormalizedData, ScreeningResult

    directory = Path(path)
    data = NormalizedData.model_validate(read_json(directory / "01_normalized.json"))
    screening = ScreeningResult.model_validate(read_json(directory / "02_screening_result.json"))
    return {
        "sales": [t.model_dump(mode="json") for t in data.sales],
        "expenses": [t.model_dump(mode="json") for t in data.expenses],
        "financials": data.financials.model_dump(mode="json"),
        "reconciliation": [r.model_dump(mode="json") for r in data.reconciliation],
        "result": screening.model_dump(mode="json"),
    }


def case_dto(package, result, run, files, *, error=None):
    case = package["case"]
    accounting = (result or {}).get("accounting_review", {})
    evidence = package["evidence_review"]
    calculation = package["calculation"]
    links = {}
    for ref in evidence["references"]:
        fid = file_id(files, ref["filename"])
        file = next((f for f in files if f["file_id"] == fid), None)
        if not file:
            continue
        link = links.setdefault(fid, {**file, "references": [], "link_reason": "계약·증빙 검토에서 인용된 자료"})
        link["references"].append(ref)
    version = package["case_version"]
    calcs = calculation["results"]
    primary = next((c for c in reversed(calcs) if c["status"] == "Completed"), None)
    primary = primary or (calcs[-1] if calcs else None)
    # A calculation is not automatically an accounting adjustment.
    # Only explicitly named adjustment operations may populate the candidate amount.
    adjustment = next(
        (
            c["result"]
            for c in reversed(calcs)
            if c["status"] == "Completed" and any(word in c["name"] for word in ("조정", "초과", "리베이트"))
        ),
        None,
    )
    if accounting.get("status") == "Pending" or error or calculation["status"] != "Completed":
        adjustment = None
    status = "Failed" if error else accounting["status"]
    return {
        "run_id": run["run_id"],
        "case_id": case["case_id"],
        "case_version": version,
        "customer_code": case["counterparty_code"],
        "customer_name": case["counterparty_name"],
        "issue": {"cutoff": "매출 기간귀속", "annual_rebate": "판매장려금", "maintenance_limit": "유지보수 비용"}.get(
            evidence.get("review_type"), case["perspective"]
        ),
        "accounting_issue": accounting.get("issue"),
        "transaction_amount_krw": case["total_amount"],
        "adjustment_amount_krw": adjustment,
        "risk": accounting.get("risk") or "Not Assessed",
        "evidence": accounting.get("evidence") or "Insufficient",
        "status": status,
        "human_decision": (result or {}).get("human_decision", "NotRequired"),
        "processing_state": (result or {}).get("processing_state", "Failed"),
        "linked_transaction_count": len(case["txn_ids"]),
        "evidence_summary": evidence["notes"],
        "evidence_links": list(links.values()),
        "allowed_actions": (result or {}).get("allowed_actions", []),
        "action": accounting.get("action", "실행 로그를 확인하고 다시 검토하세요."),
        "review_opinion": accounting.get("opinion", error or "검토 결과를 생성하지 못했습니다."),
        "selection_reason": case["selection_reason"],
        "missing_items": evidence["missing_items"],
        "transactions": [transaction(t, files) for t in case["transactions"]],
        "calculation": {**(primary or {}), "status": calculation["status"]} if primary else None,
        "calculations": calcs,
        "timeline": [],
        "control_checks": (result or {}).get("control_review", {}).get("checks", []),
        "control_review": (result or {}).get("control_review"),
        "finding_assessments": accounting.get("finding_assessments", []),
        "human_review": (result or {}).get("human_review"),
        "version_history": [
            {
                "case_version": version,
                "created_at": run.get("finished_at"),
                "reason": "전체 검토" if version == 1 else "자료·의견 재검토",
                "human_decision": (result or {}).get("human_decision", "NotRequired"),
            }
        ],
    }


def counts(bundle, cases):
    selected = {t for c in bundle["result"]["cases"] for t in c["txn_ids"]}
    total = len(bundle["sales"]) + len(bundle["expenses"])
    unresolved = {
        t for row in bundle["result"].get("analysis_errors", []) for t in row.get("row", {}).get("txn_ids", [])
    } - selected
    return {
        "total_transactions": total,
        "selected_transactions": len(selected),
        "not_selected_transactions": total - len(selected) - len(unresolved),
        "unresolved_transactions": len(unresolved),
        "case_count": len(cases),
        "review": sum(c["status"] == "Review" for c in cases),
        "pending": sum(c["status"] == "Pending" for c in cases),
        "closed": sum(c["status"] == "Closed" for c in cases),
        "failed_cases": sum(c["status"] == "Failed" for c in cases),
    }
