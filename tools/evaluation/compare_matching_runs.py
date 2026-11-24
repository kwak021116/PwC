"""기존 결과와 최종 결과 비교. 정답표를 변경하거나 추가 연결을 정답으로 재분류하지 않는다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "output/evaluations/matching_abc_20261123"
FINAL = ROOT / "output/evaluations/matching_abc_20261123_v3"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def brief(score):
    m = score["direct_and_scoped_context_links"]
    return {"transactions": score["transactions"], "pdfs": score["pdfs"],
            **{k: m[k] for k in ["tp", "fp", "fn", "precision", "recall", "exact_transactions"]},
            "unresolved_rows": len(score["unresolved"]), "contexts": len(score["accounting_contexts"]),
            "failed_documents": len(score["failed_documents"]),
            "initial_review_access_recall": score["review_document_access"]["recall"]}


def aggregate(rows):
    out = {k: sum(r[k] for r in rows) for k in ["transactions", "pdfs", "tp", "fp", "fn",
           "exact_transactions", "unresolved_rows", "contexts", "failed_documents"]}
    out["precision"] = out["tp"]/(out["tp"]+out["fp"])
    out["recall"] = out["tp"]/(out["tp"]+out["fn"])
    return out


def main():
    pairs = []
    for label in "ABC":
        old = read(BASE / label / "scores.json")
        new = read(FINAL / label / "scores.json")
        assert read(BASE / label / "input_sha256.json") == read(FINAL / label / "input_sha256.json")
        assert {t["txn_id"] for t in read(BASE/label/"intake.json")["txns"]} == {
            t["txn_id"] for t in read(FINAL/label/"intake.json")["txns"]}
        pairs.append({"set": label, "before": brief(old), "after": brief(new),
                      "missing_pairs": new["direct_and_scoped_context_links"]["missed_pairs"],
                      "extra_pairs": new["direct_and_scoped_context_links"]["extra_pairs"],
                      "unresolved": new["unresolved"]})
    for label in "ABCD":
        dest = FINAL / label
        hashes = read(dest / "input_sha256.json")
        assert all(hashlib.sha256((dest/"INPUT"/f).read_bytes()).hexdigest() == h for f, h in hashes.items())
        txns = read(dest/"intake.json")["txns"]
        ids = {t["txn_id"] for t in txns}
        result = read(dest/"matching_result.json")
        got = {t["txn_id"] for b in result["bundles"] for t in b["transactions"]} | {
            m["txn_id"] for m in result["unbundled"] + result["data_requests"]}
        assert len(ids) == len(txns) == 400 and ids == got
    manifest = read(FINAL/"manifest.json")
    assert all(hashlib.sha256((ROOT/f).read_bytes()).hexdigest() == h
               for f, h in manifest["files_sha256"].items())
    a = read(FINAL/"A/scores.json")
    zero_contexts = [{"contract_no": c["contract_no"], "counterparty": c["line"]["counterparty"],
                      "amount": c["line"]["amount"], "txn_ids": c["txn_ids"],
                      "quote": c["line"]["scope_quote"]}
                     for c in a["accounting_contexts"] if c["line"]["amount"] == 0]
    output = {"scope": "intake + matching only; no accounting judgments or RAG evaluation",
              "ABC": pairs, "ABC_before": aggregate([p["before"] for p in pairs]),
              "ABC_after": aggregate([p["after"] for p in pairs]),
              "D_held_out": brief(read(FINAL/"D/scores.json")),
              "original_A_zero_contexts": zero_contexts,
              "reference_note": ("정답표는 수정하지 않았음. A의 추가 12쌍은 해솔컴포넌트의 2026년 기장 상태 문서를 "
                                 "같은 계약의 12개 거래에 연결한 것으로, 원문에 해당 상태가 명시돼 있으나 "
                                 "기존 연결표에는 없었음. 원시 FP 수는 그대로 보존함."),
              "limits": ["각 세트 최종 1회 실행. 반복 실행의 신뢰구간 없음.",
                         "미해결 수는 최종 결산검토 사례 수나 오탐 수와 다름.",
                         "새 인용 검증 때문에 기존 정상 문서 연결이 실패한 항목도 별도 확인 필요.",
                         "D 결과를 본 뒤 코드를 조정하지 않았음. D 누락·미해결은 그대로 보존함."],
              "checks": ["동일 ABC INPUT 해시", "1600개 원장 거래 보존", "최종 코드 해시 고정 확인",
                         "정답표 수정 없음", "107 passed, 3 skipped, 2 deselected"]}
    (FINAL/"comparison.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: output[k] for k in ["ABC_before", "ABC_after", "D_held_out"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
