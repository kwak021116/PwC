"""완료된 전체 실행 두 묶음을 비교한다. 런타임이나 정답표는 변경하지 않는다."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metrics(audit):
    return {"errors_flagged": audit["errors_flagged"], "errors_total": audit["errors_total"],
            "primary_amount_matches": audit["error_amounts_matched"],
            "calculated_primary_matches":audit.get("calculated_primary_matches"),
            "all_expected_amounts_calculated":audit.get("all_expected_amounts_calculated"),
            "exact_journal_entry_cases":audit.get("exact_journal_entry_cases"),
            "normal_truth_false_positives": len(audit["normal_cases_flagged"]),
            "background_false_positive_cases": len(audit["background_cases_flagged"]),
            "pending_promoted": len(audit["pending_cases_promoted"]),
            "control_rework": audit["ai"]["states"].get("Rework", 0),
            **audit["dashboard"]}


def uploaded(folder):
    return {x["name"]:x["sha256"] for x in read(folder/"upload.json")["accepted"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--database-before", type=Path)
    parser.add_argument("--database-after", type=Path)
    args = parser.parse_args()
    rows = []
    labels = sorted(p.name for p in args.after.iterdir() if p.is_dir() and (p / "audit.json").exists())
    if not labels:
        parser.error("비교할 audit.json이 없습니다.")
    for label in labels:
        before, after = read(args.before/label/"audit.json"), read(args.after/label/"audit.json")
        same_input = uploaded(args.before/label) == uploaded(args.after/label)
        assert same_input, f"{label}: 업로드 입력 SHA 불일치"
        rows.append({"set":label, "same_input_sha256":same_input,
                     "before":metrics(before), "after":metrics(after),
                     "normal_cases_remaining":after["normal_cases_flagged"],
                     "amount_mismatches":[x for x in after["case_matrix"]
                         if x["expected"] == "오류" and not x["primary_amount_matches"]],
                     "link_warnings":after["non_transaction_cases"]})
    manifest = read(args.after/"runtime_sha256.json")
    changed = [p for p, sha in manifest.items() if hashlib.sha256((ROOT/p).read_bytes()).hexdigest() != sha]
    # AI 실행 후 DTO·화면 검증에서 발견한 표시 오류는 API 재조회로 검증한다.
    allowed_view_changes = {"backend/src/atech_review/web/adapter.py"}
    assert set(changed) <= allowed_view_changes, f"AI 분석 코드 변경: {changed}"
    if bool(args.database_before) != bool(args.database_after):
        parser.error("DB 비교 경로는 before와 after를 함께 지정해야 합니다.")
    old_path = args.database_before or args.after / "web_before.sqlite3"
    current_path = args.database_after or ROOT / "outputs/web/web.sqlite3"
    if args.database_before and not (old_path.is_file() and current_path.is_file()):
        parser.error("명시한 DB 비교 파일을 찾을 수 없습니다.")
    old_rows, modified = None, None
    if old_path.is_file() and current_path.is_file():
        old = sqlite3.connect(old_path.resolve().as_uri() + "?mode=ro", uri=True)
        current = sqlite3.connect(current_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            old_rows = list(old.execute("SELECT kind,id,value FROM records"))
            modified = [(kind,key) for kind,key,value in old_rows
                        if current.execute("SELECT value FROM records WHERE kind=? AND id=?",(kind,key)).fetchone() != (value,)]
            assert not modified, f"기존 레코드 변경: {modified}"
        finally:
            old.close()
            current.close()
    report = {"sets":rows, "analysis_code_unchanged_during_final_run":True,
              "view_files_changed_after_analysis_start":changed,
              "previous_record_count":len(old_rows) if old_rows is not None else None,
              "previous_records_modified":modified,
              "previous_records_checked":old_rows is not None,
              "model_config":str(args.after/"source_snapshot/backend/config/llm.yaml"),
              "tests":read(args.after/"test_results.json") if (args.after/"test_results.json").exists() else None,
              "limits":["ABC는 이미 진단에 사용한 자료이므로 미관측 일반화 성능의 증거가 아니다.",
                        "대표 금액은 복수 최종 분개 중 절대값이 가장 큰 값이며 손익 영향 합계가 아니다.",
                        "RAG retrieve_node는 빈 결과를 반환하므로 이번 평가는 RAG 정확도를 검증하지 않는다.",
                        "금액 일치와 통제 통과를 별도로 평가하며 미통과 잠정액은 UI 합계에서 제외한다."]}
    (args.after/"comparison.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
