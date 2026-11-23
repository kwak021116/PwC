"""실행 완료 후 연결표와 비교. 계약 검토 단계의 문서 접근 가능성과 개별 연결을 구분한다."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))
from atech_review.contract_review.unit import build_units  # noqa: E402
from atech_review.matching_schema import MatchingResult  # noqa: E402
from atech_review.schema import Transaction  # noqa: E402

OUT = ROOT / "output/evaluations/matching_abc_20261123"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metrics(expected, actual, ids):
    tp = sum(len(expected[t] & actual[t]) for t in ids)
    fp = sum(len(actual[t] - expected[t]) for t in ids)
    fn = sum(len(expected[t] - actual[t]) for t in ids)
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            "exact_transactions": sum(expected[t] == actual[t] for t in ids),
            "total_transactions": len(ids),
            "missed_files": dict(Counter(f for t in ids for f in expected[t] - actual[t])),
            "extra_files": dict(Counter(f for t in ids for f in actual[t] - expected[t])),
            "missed_pairs": [[t, f] for t in ids for f in sorted(expected[t] - actual[t])],
            "extra_pairs": [[t, f] for t in ids for f in sorted(actual[t] - expected[t])]}


def score(label):
    dest = OUT / label
    raw = read(dest / "matching_result.json")
    result = MatchingResult.model_validate(raw)
    intake = read(dest / "intake.json")
    report = read(dest / "matching_report.json")
    txns = [Transaction.model_validate(t) for t in intake["txns"]]
    ids = [t.txn_id for t in txns]
    policy = {d.file_name for d in result.common_documents}
    ref = defaultdict(set)
    links = dest / "REFERENCE/거래_증빙연결.csv"
    links = links if links.exists() else dest / "INPUT/거래_증빙연결.csv"  # 이전 실행 기록과 호환
    with open(links, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["파일명"] not in policy:
                ref[row["전표번호"]].add(row["파일명"])
    direct, scoped, visible = (defaultdict(set) for _ in range(3))
    for b in result.bundles:
        for m in b.matches:
            direct[m.txn_id].update(d.file_name for d in m.documents)
    for m in result.unbundled + result.data_requests:
        direct[m.txn_id].update(d.file_name for d in m.documents)
    for t in ids:
        scoped[t].update(direct[t])
    contexts = []
    for b in result.bundles:
        for c in b.accounting_contexts:
            for t in c.txn_ids:
                scoped[t].add(c.file_name)
            contexts.append({"contract_no": b.contract_no, **c.model_dump(mode="json")})
    units = build_units(txns, result)
    for u in units:
        for t in u.txns:
            visible[t.txn_id].update(u.documents)
    ordinary_files = {f for t in ids for f in ref[t]} - {c["file_name"] for c in contexts}
    ordinary_ref = {t: ref[t] & ordinary_files for t in ids}
    ordinary_got = {t: scoped[t] & ordinary_files for t in ids}
    missing_visible = [[t, f] for t in ids for f in sorted(ref[t] - visible[t])]
    gtzip = ROOT / "output/datasets" / f"세트{label}_전체_정답포함.zip"
    with ZipFile(gtzip) as z:
        gt = json.loads(z.read(next(n for n in z.namelist() if n.endswith("Ground_Truth.json"))).decode("utf-8-sig"))
    cases = []
    for c in gt["cases"]:
        required = set(c["documents"]) - policy
        missing = [[t, f] for t in c["transaction_ids"] for f in sorted(required - visible[t])]
        cases.append({"case_id": c["case_id"], "classification": c["classification"],
                      "all_required_documents_visible": not missing, "missing": missing})
    out = {"set": label, "transactions": len(ids), "pdfs": len(report["documents"]),
           "intake_issues": intake["issues"], "status": result.stats, "bundles": result.bundle_stats,
           "direct_links": metrics(ref, direct, ids), "direct_and_scoped_context_links": metrics(ref, scoped, ids),
           "ordinary_files_only": metrics(ordinary_ref, ordinary_got, ids),
           "review_document_access": {"required_pairs": sum(len(ref[t]) for t in ids),
             "missing_pairs": missing_visible,
             "recall": 1-len(missing_visible)/sum(len(ref[t]) for t in ids),
             "fully_visible_transactions": sum(not(ref[t]-visible[t]) for t in ids)},
           "unresolved": report["unresolved"], "failed_documents": report["failed_documents"],
           "unlinked_documents": [d.file_name for d in result.unlinked_documents],
           "accounting_contexts": contexts, "case_document_access": cases,
           "execution": read(dest / "execution.json")}
    (dest / "scores.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    m = out["direct_and_scoped_context_links"]
    keys = ["tp", "fp", "fn", "precision", "recall", "exact_transactions"]
    print(label, json.dumps({"links": {k: m[k] for k in keys},
          "review_access": out["review_document_access"], "unresolved": len(report["unresolved"]),
          "contexts": len(contexts), "failed": len(report["failed_documents"])}, ensure_ascii=False), flush=True)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sets", nargs="*", default=list("ABC"))
    parser.add_argument("--output", default="output/evaluations/matching_abc_20261123_v2")
    args = parser.parse_args()
    OUT = (ROOT / args.output).resolve()
    results = [score(label) for label in args.sets]
    (OUT / "scores.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
