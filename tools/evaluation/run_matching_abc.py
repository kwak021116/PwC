"""ABC INPUT 실제 매칭 실행 및 원시 결과 보존. 정답은 매칭 완료 후 별도 채점한다."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from atech_review.config import load_settings  # noqa: E402
from atech_review.intake import run_intake  # noqa: E402
from atech_review.matching.run import run_matching  # noqa: E402
from llm_runtime import ask_json, reset_budget  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dataset_paths import excluded_inputs, split_inputs  # noqa: E402


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sets", nargs="*", default=list("ABC"))
    parser.add_argument("--output", default="output/evaluations/matching_abc_20261123_v2")
    args = parser.parse_args()
    out = (ROOT / args.output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for label in args.sets:
        dest = out / label
        dest.mkdir(exist_ok=True)
        data = dest / "INPUT"
        data.mkdir(exist_ok=True)
        reference = dest / "REFERENCE"  # 실행 입력이 아닌 참조 파일 (채점에서만 읽는다)
        reference.mkdir(exist_ok=True)
        excluded = excluded_inputs()
        archive = ROOT / "output/datasets" / f"세트{label}_실행용_INPUT.zip"
        hashes = {}
        with ZipFile(archive) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                if Path(name).name != name:
                    raise ValueError(f"INPUT ZIP은 평면 구조여야 함: {name}")
                blob = z.read(info)
                if split_inputs([name], excluded)[1]:
                    (reference / name).write_bytes(blob)
                    continue
                (data / name).write_bytes(blob)
                hashes[name] = hashlib.sha256(blob).hexdigest()
        save(dest / "input_sha256.json", hashes)
        reset_budget()
        started = time.perf_counter()
        print(f"[{label}] START files={len(hashes)}", flush=True)

        def logged_ask(*args, _label=label, **kwargs):
            name = kwargs.get("name") or (args[3] if len(args) > 3 else "unknown")
            try:
                value, cost = ask_json(*args, **kwargs)
            except Exception as exc:
                print(f"[{_label}] API ERROR {name}: {type(exc).__name__}: {exc}", flush=True)
                raise
            print(f"[{_label}] API OK {name} usd={cost:.6f}", flush=True)
            return value, cost

        intake = run_intake(data, load_settings()["closing_date"].year, ask=logged_ask)
        save(dest / "intake.json", intake.model_dump(mode="json"))
        print(f"[{label}] INTAKE txns={len(intake.txns)} issues={len(intake.issues)}", flush=True)
        result, report = run_matching(intake.txns, data, ask=logged_ask)
        save(dest / "matching_result.json", result.model_dump(mode="json"))
        save(dest / "matching_report.json", report.model_dump(mode="json"))
        save(dest / "execution.json", {"set": label, "seconds": round(time.perf_counter()-started, 2),
             "intake_usd": intake.llm_usd, "matching_usd": report.llm_usd,
             "scope": "intake + matching only; no accounting review or RAG"})
        print(f"[{label}] DONE stats={result.stats} contexts={report.accounting_contexts} "
              f"unresolved={len(report.unresolved)} failed={len(report.failed_documents)}", flush=True)


if __name__ == "__main__":
    main()
