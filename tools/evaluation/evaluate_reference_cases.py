"""Compare actual per-case workflow results to a separate, evaluation-only specification.

This evaluator never supplies expected answers to the production Agents.
Usage: python tools/evaluation/evaluate_reference_cases.py RUN_DIR --expected EXPECTED_JSON --output REPORT_JSON
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def evaluate(directory: Path, expected: list[dict]) -> dict:
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((directory / "agent_reviews").glob("*.json"))]
    evidence_results = json.loads((directory / "03_evidence_results.json").read_text(encoding="utf-8"))
    evidence_by_id = {r["case_id"]: r for r in evidence_results}
    checks = []
    evaluated = set()
    for spec in expected:
        matches = [r for r in results if r["case"]["counterparty_code"] == spec["counterparty_code"]]
        failures = []
        actual = None
        if len(matches) != 1:
            failures.append(f"Expected one case; found {len(matches)}")
        else:
            result = matches[0]
            evaluated.add(result["case_id"])
            stage3 = evidence_by_id[result["case_id"]]
            if stage3["processing_status"] != "Completed":
                failures.append("Stage 3 technically failed; Pending is not a valid business result")
            draft = result["accounting_review"]
            actual = {key: draft[key] for key in ("risk", "evidence", "status")}
            actual["control"] = result["control_review"]["disposition"]
            actual["processing_state"] = result["processing_state"]
            for key in ("risk", "evidence", "status"):
                if actual[key] != spec[key]:
                    failures.append(f"{key}: expected={spec[key]}, actual={actual[key]}")
            if actual["control"] != "Pass":
                failures.append("Independent control did not pass")
            failed = [c["code"] for c in result["control_review"]["checks"] if c["passed"] is False]
            failures.extend(f"Control check failed: {code}" for code in failed)
            package = json.loads((directory / "handoffs" / f"{result['case_id']}.json").read_text(encoding="utf-8"))
            completed = [r for r in package["calculation"]["results"] if r["status"] == "Completed"]
            actual["calculation_amounts"] = [r["result"] for r in completed]
            amount = spec.get("calculated_amount_krw")
            if amount is not None and amount not in actual["calculation_amounts"]:
                failures.append(f"Calculated amount missing: {amount}")
            if spec["status"] == "Pending":
                if completed:
                    failures.append("Insufficient evidence produced a completed calculation")
                if not package["evidence_review"]["missing_items"]:
                    failures.append("Pending has no missing evidence items")
            if spec["status"] == "Review" and not draft["accountant_decision_required"]:
                failures.append("Review case has no accountant decision gate")
            if spec["status"] == "Closed" and draft["accountant_decision_required"]:
                failures.append("Closed case still requires an accountant decision")
        checks.append({"test": spec["label"], "expected": spec, "actual": actual, "passed": not failures, "failures": failures})
    source = json.loads((directory / "stage12_source.json").read_text(encoding="utf-8"))
    return {
        "run_dir": str(directory), "stage12_source": source["source"],
        "reference_passed": sum(r["passed"] for r in checks), "reference_total": len(checks),
        "selected_case_count": len(results), "cases": checks,
        "additional_candidates": [
            {"case_id": r["case_id"], "name": r["case"]["counterparty_name"],
             "risk": r["accounting_review"]["risk"], "status": r["accounting_review"]["status"]}
            for r in results if r["case_id"] not in evaluated
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--expected", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = evaluate(args.run_dir, json.loads(args.expected.read_text(encoding="utf-8")))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Reference cases: {report['reference_passed']}/{report['reference_total']}; candidates: {report['selected_case_count']}")
    return 0 if report["reference_passed"] == report["reference_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
