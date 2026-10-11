from __future__ import annotations

import argparse
import json
from pathlib import Path

from .crew import run_review_package
from .models import ReviewPackage


def main() -> None:
    parser = argparse.ArgumentParser(description="CrewAI Agent03 Accounting Review + Agent04 Control Review")
    parser.add_argument("input", type=Path, help="Stages 2-4 handoff JSON (ReviewPackage)")
    parser.add_argument("--output", type=Path, default=Path("outputs/agent-review.json"))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    package = ReviewPackage.model_validate_json(args.input.read_text(encoding="utf-8"))
    result = run_review_package(package, verbose=args.verbose)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Case {result.case_id} · Control {result.control_review.disposition} · saved {args.output.resolve()}")


if __name__ == "__main__":
    main()
