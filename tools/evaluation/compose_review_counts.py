"""평가 정답에 따른 검토 목록 구성을 집계한다. 목록이나 실행 결과는 변경하지 않는다."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def composition(folder):
    audit, cases = read(folder/"audit.json"), read(folder/"cases.json")
    by_id = {c["case_id"]:c for c in cases}
    closed = {c["case_id"] for c in cases if c["status"] == "Closed" and c["human_decision"] == "NotRequired"}
    links = {c["case_id"] for c in cases if c["reason"] == "Link"}
    errors = [r for r in audit["case_matrix"] if r["expected"] == "오류" and r["flagged"]]
    error_ids = {i for r in errors for i in r["ui_case_ids"] if i not in closed}
    pending_ids = {i for r in audit["case_matrix"] if r["expected"] == "증빙 부족·상충"
                   for i in r["ui_case_ids"] if i not in closed}
    normal_ids = {i for r in audit["case_matrix"] if r["expected"] == "정상"
                  for i in r["ui_case_ids"] if i not in closed}
    normal_ids |= {c["case_id"] for c in audit["background_cases_flagged"]}
    normal_ids -= error_ids | pending_ids
    covered = closed | links | error_ids | pending_ids | normal_ids
    out = {"actual_error_issues":len(errors),
           "additional_items_for_same_error":len(error_ids)-len(errors),
           "legitimate_missing_or_conflicting_evidence":len(pending_ids),
           "unnecessary_normal_reviews":len(normal_ids),"link_warnings":len(links),
           "normal_closed_history":len(closed),"other_items":len(set(by_id)-covered),"total":len(cases),
           "unnecessary_review_parties":[by_id[i]["customer_name"] for i in sorted(normal_ids)],
           "normal_closed_ids":sorted(closed)}
    assert sum(out[k] for k in ["actual_error_issues","additional_items_for_same_error",
        "legitimate_missing_or_conflicting_evidence","unnecessary_normal_reviews","link_warnings",
        "normal_closed_history","other_items"]) == len(cases), "범주 중복 또는 집계 누락"
    return out


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--before",type=Path,required=True)
    parser.add_argument("--after",type=Path,required=True)
    args=parser.parse_args()
    rows=[{"set":label,"before":composition(args.before/label),"after":composition(args.after/label)} for label in "ABC"]
    (args.after/"case_composition.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(rows,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
