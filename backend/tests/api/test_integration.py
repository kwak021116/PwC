"""HTTP contract tests using typed teammate results; no LLM calls or external writes."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app
from backend.services import analysis, result_adapter, store
from changhoon_review import full_pipeline, repository
from changhoon_review.models import AgentReviewResponse, ReviewPackage

ROOT = Path(__file__).resolve().parents[3]


def make_output(output, **kwargs):
    """Real Stage 1/2 snapshot shape, with explicitly synthetic Stage 3–6 fixtures."""
    output.mkdir(parents=True)
    source = ROOT / "snapshots/stage12/raw/run1"
    for name in ("01_normalized.json", "02_screening_result.json"):
        shutil.copy2(source / name, output / name)
    screening = result_adapter.read_json(output / "02_screening_result.json")
    screening["cases"] = screening["cases"][:3]
    (output / "02_screening_result.json").write_text(json.dumps(screening))
    for filename, status in (("03_evidence_results.json", "Completed"), ("04_calculation_results.json", "Skipped")):
        (output / filename).write_text(json.dumps([
            {"case_id": case["case_id"], "processing_status": status} for case in screening["cases"]
        ]), encoding="utf-8")
    (output / "handoffs").mkdir()
    for case in screening["cases"]:
        package = ReviewPackage.model_validate(
            {
                "run_id": output.name,
                "case_version": 1,
                "case": case,
                "evidence_review": {
                    "status": "Insufficient",
                    "notes": ["통합 테스트 자료"],
                    "missing_items": ["추가 검수확인서"],
                    "references": [],
                },
                "calculation": {"status": "Skipped", "required": False, "results": []},
            }
        )
        (output / "handoffs" / f"{case['case_id']}.json").write_text(package.model_dump_json())
    return output


def fake_review(package):
    cases = [p.stem for p in sorted(_OUTPUT.glob("handoffs/*.json"))]
    index = cases.index(package.case.case_id)
    if index == 2:
        raise ValueError("명시적인 테스트용 분석 실패")
    status = "Review" if index == 0 else "Pending"
    return AgentReviewResponse.model_validate(
        {
            "run_id": package.run_id,
            "case_id": package.case.case_id,
            "case_version": package.case_version,
            "case": package.case.model_dump(mode="json"),
            "accounting_review": {
                "case_id": package.case.case_id,
                "risk": "High" if index == 0 else "Not Assessed",
                "evidence": "Sufficient" if index == 0 else "Insufficient",
                "status": status,
                "issue": "테스트 의견",
                "opinion": "명시적인 통합 테스트 결과",
                "action": "검토하세요",
            },
            "control_review": {
                "case_id": package.case.case_id,
                "disposition": "Pass",
                "checks": [{"code": "T1", "label": "원문 확인", "passed": True, "message": "테스트 통과"}],
                "accountant_handoff_summary": "테스트 통제 결과",
            },
            "human_decision": "Awaiting" if index == 0 else "NotRequired",
            "processing_state": "WaitingHuman",
            "allowed_actions": ["Approve", "Reject"] if index == 0 else ["AddEvidence", "CreateRequest"],
        }
    )


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        if not (ROOT / "data/raw").is_dir() or not (ROOT / "snapshots/stage12/raw/run1").is_dir():
            self.skipTest("Shared course inputs and replay fixtures are local-only; see README.")
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.env = patch.dict(
            os.environ,
            {"ATECH_STORAGE_DIR": str(self.directory / "storage"), "CREWAI_STORAGE_DIR": str(self.directory / "crew")},
        )
        self.env.start()
        self.db = patch.object(repository, "DATABASE", self.directory / "agent.sqlite3")
        self.db.start()
        self.client = TestClient(app)
        self.dataset = self.client.post(
            "/api/v1/datasets", json={"client_name": "통합 테스트", "closing_date": "2026-12-31"}
        ).json()
        self.did = self.dataset["dataset_id"]
        files = [p for p in (ROOT / "data/raw").rglob("*") if p.suffix == ".xlsx"]
        response = self.client.post(
            f"/api/v1/datasets/{self.did}/files",
            files=[("files", (p.name, p.read_bytes())) for p in files],
            data={"relative_paths": json.dumps([p.name for p in files])},
        )
        self.assertEqual(len(response.json()["accepted"]), 3)

    def tearDown(self):
        self.db.stop()
        self.env.stop()
        self.temp.cleanup()

    def complete_run(self):
        global _OUTPUT
        from atech_review import integrated_run
        from changhoon_review import crew

        _OUTPUT = self.directory / "pipeline"
        job_id = "test-job"
        full_pipeline._JOBS[job_id] = {}

        def execute_received_pipeline(**kwargs):
            self.assertEqual(Path(kwargs["data_dir"]), self.directory / "inputs")
            return make_output(kwargs["run_dir"])

        with (
            patch.object(integrated_run, "run_integrated", side_effect=execute_received_pipeline),
            patch.object(crew, "run_review_package", side_effect=fake_review),
        ):
            full_pipeline._run_full_pipeline(
                job_id, full_pipeline.FullRunRequest(), data_dir=self.directory / "inputs", output_dir=_OUTPUT
            )
        job = full_pipeline.get_full_run(job_id)
        self.assertEqual(job["status"], "CompletedWithFailures", job)
        self.assertEqual(len(job["results"]), 3)
        self.assertEqual(job["results"][0]["status"], "Review")
        self.assertEqual(job["results"][0]["run_id"] if "run_id" in job["results"][0] else job["run_id"], job["run_id"])
        manifest = self.client.post(
            f"/api/v1/datasets/{self.did}/manifests", json={"closing_date": "2026-12-31"}
        ).json()

        def finish_fixture(run_id):
            analysis.finish(store.get("run", run_id), _OUTPUT, job)

        with (
            patch.object(analysis, "configured", return_value=True),
            patch.object(analysis, "ready", return_value=True),
            patch.object(analysis, "execute", side_effect=finish_fixture),
        ):
            response = self.client.post(
                "/api/v1/runs", json={"manifest_id": manifest["manifest_id"]}, headers={"Idempotency-Key": "test-run"}
            )
        self.assertEqual(response.status_code, 202, response.text)
        self.run = response.json()
        self.rid = self.run["run_id"]
        self.assertEqual(self.run["status"], "Completed")
        return manifest

    def test_results_filters_financials_and_decision_persistence(self):
        manifest = self.complete_run()
        run = self.client.get(f"/api/v1/runs/{self.rid}").json()
        self.assertEqual(run["counts"]["case_count"], 3)
        self.assertEqual(run["counts"]["failed_cases"], 1)
        self.assertEqual(run["counts"]["pending"], 1)
        dataset = self.client.get(f"/api/v1/datasets/{self.did}").json()
        self.assertEqual(len(dataset["financial_summary"]), 7)
        self.assertEqual(len(dataset["monthly_sales"]), 12)
        items = self.client.get(f"/api/v1/runs/{self.rid}/cases?status=Review").json()
        self.assertEqual(items["total"], 1)
        case = items["items"][0]
        self.assertEqual(case["allowed_actions"], ["Approve", "Reject"])
        self.assertIsNone(case["adjustment_amount_krw"])
        cid = case["case_id"]
        route = f"/api/v1/runs/{self.rid}/cases/{cid}/decisions"
        body = {"expected_case_version": 1, "decision": "Approved", "memo": "확인"}
        headers = {"Idempotency-Key": "decision"}
        decision = self.client.post(route, json=body, headers=headers)
        self.assertEqual(decision.status_code, 200, decision.text)
        self.assertEqual(decision.json()["human_decision"], "Approved")
        self.assertEqual(decision.json()["status"], "Review")
        self.assertEqual(self.client.post(route, json=body, headers=headers).json(), decision.json())
        detail = TestClient(app).get(f"/api/v1/runs/{self.rid}/cases/{cid}").json()
        self.assertEqual(detail["human_review"]["memo"], "확인")
        conflict = self.client.post(route, json={**body, "memo": "다른 내용"}, headers=headers)
        self.assertEqual(conflict.status_code, 409)
        response = self.client.post(
            "/api/v1/runs", json={"manifest_id": manifest["manifest_id"]}, headers={"Idempotency-Key": "test-run"}
        )
        self.assertEqual(response.json()["run_id"], self.rid)
        self.assertEqual(response.json()["status"], "Completed")

    def test_pending_requests_and_failed_case_actions(self):
        self.complete_run()
        cases = self.client.get(f"/api/v1/runs/{self.rid}/cases").json()["items"]
        pending = next(c for c in cases if c["status"] == "Pending")
        failed = next(c for c in cases if c["status"] == "Failed")
        self.assertEqual(failed["allowed_actions"], [])
        self.assertIsInstance(failed["risk"], str)
        response = self.client.post(
            "/api/v1/requests",
            json={
                "run_id": self.rid,
                "case_id": pending["case_id"],
                "expected_case_version": 1,
                "required_items": ["검수확인서"],
                "reason": "귀속일 확인",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        request = response.json()
        self.assertEqual(self.client.get(f"/api/v1/requests?dataset_id={self.did}").json()["total"], 1)
        sent = self.client.post(
            f"/api/v1/requests/{request['request_id']}/sent-record",
            json={"sent_at": "2026-10-11T10:00:00+09:00", "note": "외부 발송 기록"},
        )
        self.assertEqual(sent.json()["status"], "Sent")
        decision = self.client.post(
            f"/api/v1/runs/{self.rid}/cases/{pending['case_id']}/decisions",
            json={"expected_case_version": 1, "decision": "Approved"},
            headers={"Idempotency-Key": "blocked"},
        )
        self.assertEqual(decision.status_code, 409)
        conflict = self.client.post(
            "/api/v1/requests",
            json={
                "run_id": self.rid,
                "case_id": pending["case_id"],
                "expected_case_version": 2,
                "required_items": ["확인서"],
                "reason": "확인",
            },
        )
        self.assertEqual(conflict.json()["error"]["code"], "CASE_VERSION_CONFLICT")

    def test_reevaluation_versions_and_failure_preserve_previous_result(self):
        from backend.services import reevaluation

        self.complete_run()
        pending = next(c for c in store.get("cases", self.rid) if c["status"] == "Pending")
        pdf = next((ROOT / "data/raw").rglob("*.pdf"))
        response = self.client.post(
            f"/api/v1/datasets/{self.did}/files",
            files=[("files", ("추가확인서.pdf", pdf.read_bytes()))],
            data={"relative_paths": json.dumps(["추가확인서.pdf"])},
        )
        fid = response.json()["accepted"][0]["file_id"]
        preview = self.client.get(f"/api/v1/files/{fid}/pages/1")
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.json()["text"])
        route = f"/api/v1/runs/{self.rid}/cases/{pending['case_id']}/reevaluations"
        body = {"expected_case_version": 1, "added_file_ids": [fid]}
        with (
            patch.object(reevaluation.subprocess, "Popen") as process,
            patch.object(analysis, "configured", return_value=True),
            patch.object(analysis, "ready", return_value=True),
        ):
            process.return_value.pid = os.getpid()
            process.return_value.poll.return_value = None
            response = self.client.post(route, json=body, headers={"Idempotency-Key": "reevaluate"})
            self.assertEqual(response.status_code, 202, response.text)
            job = response.json()
            work = store.storage_root() / "jobs" / job["job_id"]
            package = ReviewPackage.model_validate(store.get("package", f"{self.rid}:{pending['case_id']}"))
            package.case_version = 2
            result = fake_review(package)
            (work / "result.json").write_text(
                json.dumps(
                    {
                        "status": "Completed",
                        "package": package.model_dump(mode="json"),
                        "result": result.model_dump(mode="json"),
                    }
                )
            )
            refreshed = self.client.get(f"/api/v1/jobs/{job['job_id']}")
            self.assertEqual(refreshed.json()["status"], "Completed", refreshed.text)
            detail = self.client.get(f"/api/v1/runs/{self.rid}/cases/{pending['case_id']}").json()
            self.assertEqual(detail["case_version"], 2)
            self.assertEqual(len(detail["version_history"]), 2)
            old = self.client.get(f"/api/v1/runs/{self.rid}/cases/{pending['case_id']}?version=1").json()
            self.assertEqual(old["case_version"], 1)
            response = self.client.post(
                route, json={**body, "expected_case_version": 2}, headers={"Idempotency-Key": "reevaluate-failed"}
            )
            failed_job = response.json()
            work = store.storage_root() / "jobs" / failed_job["job_id"]
            (work / "result.json").write_text(json.dumps({"status": "Failed"}))
            self.assertEqual(self.client.get(f"/api/v1/jobs/{failed_job['job_id']}").json()["status"], "Failed")
            preserved = self.client.get(f"/api/v1/runs/{self.rid}/cases/{pending['case_id']}").json()
            self.assertEqual(preserved["case_version"], 2)
            self.assertEqual(preserved["review_opinion"], detail["review_opinion"])
            reevaluation._PROCESSES.clear()

    def test_source_verification_uses_uploaded_run_inputs(self):
        from openpyxl import Workbook

        from changhoon_review.controls import _read_reference_source

        default = self.directory / "default-source"
        uploaded = self.directory / "uploaded-source"
        for folder, value in [(default, "기본 자료"), (uploaded, "실제 업로드 자료")]:
            folder.mkdir()
            workbook = Workbook()
            workbook.active.append([value])
            workbook.save(folder / "proof.xlsx")
            workbook.close()
        with patch.dict(os.environ, {"ATECH_SOURCE_DIR": str(default), "ATECH_RUN_SOURCE_DIR": str(uploaded)}):
            source = _read_reference_source("proof.xlsx", "XLSX", None, "Sheet", 1)
            self.assertIn("실제 업로드 자료", source)
            self.assertNotIn("기본 자료", source)

    def test_zero_selected_cases_is_a_valid_completed_pipeline(self):
        from atech_review import integrated_run

        output = self.directory / "empty"
        full_pipeline._JOBS["empty-job"] = {}

        def empty_output(**kwargs):
            make_output(kwargs["run_dir"])
            screening = result_adapter.read_json(output / "02_screening_result.json")
            screening["cases"] = []
            (output / "02_screening_result.json").write_text(json.dumps(screening))
            for path in (output / "handoffs").iterdir():
                path.unlink()
            return output

        with patch.object(integrated_run, "run_integrated", side_effect=empty_output):
            full_pipeline._run_full_pipeline("empty-job", full_pipeline.FullRunRequest(), output_dir=output)
        job = full_pipeline.get_full_run("empty-job")
        self.assertEqual(job["status"], "Completed", job)
        self.assertEqual(job["results"], [])

    def test_upload_excludes_reference_and_path_traversal(self):
        response = self.client.post(
            f"/api/v1/datasets/{self.did}/files",
            files=[("files", ("ground_truth.xlsx", b"PKtest")), ("files", ("../escape.pdf", b"%PDF-test"))],
            data={"relative_paths": json.dumps(["_강사용/ground_truth.xlsx", "escape.pdf"])},
        )
        self.assertEqual(len(response.json()["accepted"]), 0)
        self.assertEqual(len(response.json()["excluded"]), 1)
        self.assertEqual(len(response.json()["errors"]), 1)
        self.assertFalse((self.directory / "escape.pdf").exists())
