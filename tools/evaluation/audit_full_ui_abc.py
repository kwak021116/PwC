"""전체 웹 실행의 체크포인트·UI API·정답을 대조한다. 검토 결정이나 실행 상태는 변경하지 않는다."""
from __future__ import annotations

import csv
import io
import json
import os
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from zipfile import ZipFile

from dataset_paths import dataset_roots
from journal_entries import compare_entries

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/src"))
from atech_review.web import runs, store  # noqa: E402

OUT = ROOT / os.environ.get("ATECH_EVAL_OUTPUT", "output/evaluations/full_ui_abc_20261123")


def fallback(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    raise TypeError(type(obj).__name__)


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=fallback), encoding="utf-8")


def audit(label, record):
    dest = OUT / label
    run = store.get("run", record["run_id"])
    if run["status"] != "Completed":
        print(label, run["status"], flush=True)
        return None
    snap = runs.graph().get_state({"configurable": {"thread_id": run["run_id"]}})
    state = snap.values
    save(dest/"checkpoint_state.json", state)
    for key, name in [("intake", "0_intake.json"), ("matching", "1_matching_result.json"),
                      ("matching_report", "1_matching_report.json"), ("review", "2_contract_review_result.json"),
                      ("review_report", "2_contract_review_report.json"), ("agent_results", "agent_results.json")]:
        save(dest/name, state.get(key))
    cases = json.loads((dest/"cases.json").read_text(encoding="utf-8"))
    assert run["counts"]["case_count"] == len(cases)
    total_transactions = len(state["txns"])
    assert run["counts"]["total_transactions"] == total_transactions
    selected = {t["transaction_id"] for c in cases for t in c["transactions"]}
    assert len(selected) == run["counts"]["selected_transactions"]
    assert len(selected) + run["counts"]["not_selected_transactions"] == total_transactions
    months = json.loads((dest/"monthly.json").read_text(encoding="utf-8"))["items"]
    assert sum(m["sales_count"]+m["expenses_count"] for m in months) == total_transactions
    assert sum(m["sales_krw"]+m["expenses_krw"] for m in months) == sum(t.amount for t in state["txns"])
    roots = dataset_roots()
    if label in roots:
        answers = roots[label] / "평가자전용"
        truth = json.loads((answers / "Ground_Truth.json").read_text(encoding="utf-8-sig"))
        labels = list(csv.DictReader(io.StringIO((answers / "거래별_정답라벨.csv").read_text(encoding="utf-8-sig"))))
    else:
        with ZipFile(ROOT / "output/datasets" / f"세트{label}_전체_정답포함.zip") as z:
            truth = json.loads(z.read(next(n for n in z.namelist() if n.endswith("Ground_Truth.json"))).decode("utf-8-sig"))
            label_name = next(n for n in z.namelist() if n.endswith("거래별_정답라벨.csv"))
            labels = list(csv.DictReader(io.StringIO(z.read(label_name).decode("utf-8-sig"))))
    background = {r["txn_id"] for r in labels if not (r.get("case_id") or r.get("case_ids"))}
    def requires_review(c):
        return c["status"] != "Closed" or c["human_decision"] != "NotRequired"
    background_cases = [c for c in cases if requires_review(c) and background & {t["transaction_id"] for t in c["transactions"]}]
    background_claims = {i for u in state["review"].reviews for f in u.findings if f.status != "ok"
                         for i in f.txn_ids if i in background}
    rows = []
    for gt in truth["cases"]:
        ids = set(gt["transaction_ids"])
        found = [c for c in cases if ids & {t["transaction_id"] for t in c["transactions"]}]
        candidates = [c["adjustment_amount_krw"] for c in found if c["adjustment_amount_krw"] is not None]
        expected = max((abs(j["amount_krw"]) for j in gt.get("adjustments", [])), default=None)
        expected_amounts = sorted({abs(j["amount_krw"]) for j in gt.get("adjustments", [])})
        calculated = sorted({abs(a.amount) for a in state["review"].adjustments
                             if a.status == "done" and a.amount is not None and ids & set(a.txn_ids)})
        calculated_primary = max(calculated, default=None)
        rows.append({"case": gt["case_id"], "counterparty": gt["counterparty"], "expected": gt["classification"],
                     "expected_primary_amount": expected, "ui_case_ids": [c["case_id"] for c in found],
                     "ui_statuses": [c["status"] for c in found], "ui_reasons": [c["reason"] for c in found],
                     "amounts": candidates, "primary_amount_matches": expected in candidates if expected else None,
                     "flagged": any(requires_review(c) for c in found), "issues": [c["issue"] for c in found]})
        rows[-1].update({"calculated_amounts":calculated, "expected_amounts":expected_amounts,
                        "calculated_primary_amount":calculated_primary,
                        "calculated_primary_matches":calculated_primary == expected if expected else None,
                        "all_expected_amounts_calculated":set(expected_amounts) <= set(calculated) if expected_amounts else None})
        rows[-1]["journal_entries"] = compare_entries(gt, state["review"].model_dump(mode="json"))
    packages = state.get("packages", [])
    agents = state.get("agent_results", [])
    assert len(packages) == len(agents)
    out = {"set": label, "dataset_id": record["dataset_id"], "run_id": record["run_id"],
           "graph_state": run["graph_state"], "counts": run["counts"], "case_matrix": rows,
           "dashboard": {"case_count": len(cases), "selected_transactions": len(selected),
             "adjustment_candidates_krw": sum(c["adjustment_amount_krw"] or 0 for c in cases),
             "candidate_cases": sum(bool(c["adjustment_amount_krw"]) for c in cases),
             "remaining_reviews": sum(c["human_decision"] != "NotRequired" and c["stage"] != "Done" for c in cases),
             "confirmed_adjustments_krw": 0},
           "ai": {"packages": len(packages), "opinions": len(agents),
                  "states": dict(Counter(r["processing_state"] for r in agents))},
           "errors_flagged": sum(r["flagged"] for r in rows if r["expected"] == "오류"),
           "errors_total": sum(r["expected"] == "오류" for r in rows),
           "normal_cases_flagged": [r["case"] for r in rows if r["expected"] == "정상" and r["flagged"]],
           "background_cases_flagged": [{"case_id": c["case_id"], "customer_name": c["customer_name"],
                                         "selected_rows": len(c["transactions"])} for c in background_cases],
           "background_finding_transaction_ids": sorted(background_claims),
           "pending_cases_promoted": [r["case"] for r in rows if r["expected"] == "증빙 부족·상충"
                                      and r["flagged"] and "Pending" not in r["ui_statuses"]],
           "error_amounts_matched": sum(bool(r["primary_amount_matches"]) for r in rows if r["expected"] == "오류"),
           "calculated_primary_matches": sum(bool(r["calculated_primary_matches"]) for r in rows if r["expected"] == "오류"),
           "all_expected_amounts_calculated":sum(bool(r["all_expected_amounts_calculated"]) for r in rows if r["expected"] == "오류"),
           "exact_journal_entry_cases":sum(r["journal_entries"]["exact_match"] for r in rows if r["expected"] == "오류"),
           "non_transaction_cases": [{k: c.get(k) for k in ["case_id", "customer_name", "reason", "review_opinion"]}
                                     for c in cases if not c["transactions"]],
           "rag": "Current retrieve_node returns []; not an integrated retrieval evaluation",
           "ui_consistency": "API counts and monthly totals verified against checkpoint; browser verification separate"}
    save(dest/"audit.json", out)
    print(label, json.dumps({k: out[k] for k in ["dashboard", "ai", "errors_flagged", "normal_cases_flagged",
                                                "error_amounts_matched"]}, ensure_ascii=False), flush=True)
    return out


if __name__ == "__main__":
    registry = json.loads((OUT/"projects.json").read_text(encoding="utf-8"))
    results = [r for label in sys.argv[1:] or list("ABC") if label in registry
               if (r := audit(label, registry[label])) is not None]
    save(OUT/"audits.json", results)
