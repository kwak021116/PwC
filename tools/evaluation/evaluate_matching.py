"""1번 매칭 평가: 원장·문서만으로 매칭한 결과를 거래-증빙 연결표와 비교한다.

연결표는 매칭에 쓰지 않는다 (실제 자료에는 없다). 이 도구만 비교 기준으로 읽는다.
평가자 전용 정답은 쓰지 않는다. 문서 해석은 캐시를 공유하므로 다시 돌리면 LLM 비용이 거의 없다.

    python tools/evaluation/evaluate_matching.py data/set_a_manufacturing_export_400/INPUT [...]
"""

from __future__ import annotations

import csv
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from atech_review.config import load_settings, load_yaml  # noqa: E402
from atech_review.matching.run import run_matching  # noqa: E402
from atech_review.normalize import normalize  # noqa: E402
from llm_runtime import reset_budget  # noqa: E402


def _reference(data_dir: Path, policy_files: set[str]) -> dict[str, set[str]] | None:
    cfg = load_yaml("matching.yaml")["evaluation_reference"]
    path = data_dir / cfg["file"]
    if not path.is_file():
        return None
    ref: dict[str, set[str]] = defaultdict(set)
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r[cfg["columns"]["file_name"]] not in policy_files:  # 공통 문서는 거래별 연결에서 뺀다
                ref[r[cfg["columns"]["txn_id"]]].add(r[cfg["columns"]["file_name"]])
    return ref


def evaluate(data_dir: Path) -> dict:
    settings = load_settings()
    data = normalize(data_dir, settings["files"], settings["closing_date"].year, load_yaml("columns.yaml"))
    txns = data.sales + data.expenses
    reset_budget()
    t0 = time.perf_counter()
    got, report = run_matching(txns, data_dir)
    seconds = round(time.perf_counter() - t0, 1)

    out = {
        "data_dir": str(data_dir),
        "transactions": len(txns),
        "status": got.stats,
        "bundles": got.bundle_stats,
        "agent": {"ambiguous": report.ambiguous, "resolved": report.resolved_by_agent,
                  "unresolved": len(report.unresolved), "failed_documents": report.failed_documents},
        "unlinked_documents": [d.file_name for d in got.unlinked_documents],  # 사람 검토로 보고된 문서
        "llm_usd": report.llm_usd,
        "seconds": seconds,
        "unresolved_reasons": [u["reason"] for u in report.unresolved][:5],
    }
    policy = {d.file_name for d in got.common_documents}
    ref = _reference(data_dir, policy)
    if ref is None:
        out["reference"] = "연결표 없음 — 비교 생략"
        return out
    got_files = {m.txn_id: {d.file_name for d in m.documents} for m in got.all_matches}
    ids = [t.txn_id for t in txns]
    tp = sum(len(ref[t] & got_files[t]) for t in ids)
    fp = sum(len(got_files[t] - ref[t]) for t in ids)
    fn = sum(len(ref[t] - got_files[t]) for t in ids)
    out["exact_document_set"] = f"{sum(ref[t] == got_files[t] for t in ids)}/{len(ids)}"
    out["links"] = {"tp": tp, "fp": fp, "fn": fn,
                    "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                    "recall": round(tp / (tp + fn), 4) if tp + fn else None}
    out["missed_files"] = dict(Counter(f for t in ids for f in ref[t] - got_files[t]).most_common(8))
    out["extra_files"] = dict(Counter(f for t in ids for f in got_files[t] - ref[t]).most_common(8))
    return out


HEADER = "set | precision | recall | exact | fp | fn | ambiguous | unresolved | unlinked_docs | failed_docs | usd | sec"


def _row(name: str, r: dict) -> str:
    links = r.get("links") or {}
    return " | ".join(str(x) for x in [
        name, links.get("precision", "-"), links.get("recall", "-"), r.get("exact_document_set", "-"),
        links.get("fp", "-"), links.get("fn", "-"), r["agent"]["ambiguous"], r["agent"]["unresolved"],
        len(r["unlinked_documents"]), len(r["agent"]["failed_documents"]), r["llm_usd"], r["seconds"]])


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("dirs", nargs="+")
    p.add_argument("--details", default="", help="결과 JSON을 저장할 폴더")
    args = p.parse_args()
    print(HEADER, flush=True)
    for d in args.dirs:
        path = Path(d).resolve()
        name = path.parent.name if path.name == "INPUT" else path.name
        result = evaluate(path)
        print(_row(name, result), flush=True)
        if args.details:
            out = Path(args.details) / f"{name}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
