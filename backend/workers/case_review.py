import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))
from backend.workers.full_review import atomic_write  # noqa: E402


def main(directory):
    from dotenv import load_dotenv

    from atech_review.config import load_settings
    from atech_review.evidence_schema import EvidenceReviewResult
    from atech_review.integration_handoff import build_review_packages
    from atech_review.schema import NormalizedData, ScreeningResult
    from atech_review.stage3 import run_stage3
    from atech_review.stage4 import run_stage4
    from changhoon_review.crew import run_review_package
    from changhoon_review.models import ReviewPackage

    load_dotenv(ROOT / ".env", override=False)
    try:
        inputs = json.loads((directory / "input.json").read_text())
        original = Path(inputs["result_dir"])
        screening = ScreeningResult.model_validate_json((original / "02_screening_result.json").read_text())
        screening.cases = [c for c in screening.cases if c.case_id == inputs["case_id"]]
        if len(screening.cases) != 1:
            raise ValueError("선정 Case를 찾을 수 없습니다.")
        normalized = NormalizedData.model_validate_json((original / "01_normalized.json").read_text())
        evidence = None
        if inputs["return_stage"] == "Accounting":
            package = ReviewPackage.model_validate(inputs["package"])
        else:
            if inputs["return_stage"] == "Calculation" and inputs.get("evidence_native"):
                evidence = [EvidenceReviewResult.model_validate(inputs["evidence_native"])]
            else:
                _, evidence, _ = run_stage3(screening, directory / "inputs", load_settings()["llm"])
            calculations, _ = run_stage4(screening, evidence, normalized)
            package = build_review_packages(screening, evidence, calculations, inputs["backend_run_id"])[0]
        package.case_version = inputs["case_version"]
        result = run_review_package(package)
        atomic_write(
            directory / "result.json",
            {
                "status": "Completed",
                "package": package.model_dump(mode="json"),
                "result": result.model_dump(mode="json"),
                "evidence_native": evidence[0].model_dump(mode="json") if evidence else None,
            },
        )
    except Exception as error:
        atomic_write(directory / "result.json", {"status": "Failed", "error_type": type(error).__name__})
        raise


if __name__ == "__main__":
    main(Path(sys.argv[1]))
