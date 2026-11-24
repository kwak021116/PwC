"""ABC 전체 AI 실행을 웹 API로 시작하고 UI와 같은 결과를 보존한다. 회계사 결정은 입력하지 않는다."""
from __future__ import annotations

import json
import os
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
from dataset_paths import dataset_roots, selected_labels, split_inputs

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / os.environ.get("ATECH_EVAL_OUTPUT", "output/evaluations/full_ui_abc_20261123")
PORT = int(os.environ.get("ATECH_EVAL_PORT", "8001"))
PREFIX = os.environ.get("ATECH_EVAL_PREFIX", "통합검증")


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def request(client, method, path, **kwargs):
    for attempt in range(3):
        try:
            r = client.request(method, path, **kwargs)
            break
        except (httpx.RemoteProtocolError, httpx.ConnectError):
            if method != "GET" or attempt == 2:
                raise
    if not r.is_success:
        raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:800]}")
    return r.json()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    registry_path = OUT / "projects.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.exists() else {}
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}/api/v1", timeout=120,
                      limits=httpx.Limits(keepalive_expiry=2)) as client:
        roots = dataset_roots()
        labels = selected_labels(roots)
        closing = request(client, "GET", "/settings")["closing_date"]
        for label in labels:
            dest = OUT / label
            dest.mkdir(exist_ok=True)
            if label not in registry:
                data = request(client, "POST", "/datasets", json={
                    "client_name": f"{PREFIX}_{label}", "closing_date": closing})
                did = data["dataset_id"]
                registry[label] = {"dataset_id": did}
                save(registry_path, registry)
            record = registry[label]
            did = record["dataset_id"]
            if "manifest_id" not in record:
                folder = (roots[label] / "INPUT" if label in roots else
                          ROOT / "output/evaluations/matching_abc_20261123_v3" / label / "INPUT")
                paths, skipped = split_inputs(p for p in sorted(folder.iterdir()) if p.is_file())
                with ExitStack() as stack:
                    files = [("files", (p.name, stack.enter_context(p.open("rb")), "application/octet-stream"))
                             for p in paths if p.is_file()]
                    uploaded = request(client, "POST", f"/datasets/{did}/files", files=files,
                                       data={"relative_paths": json.dumps([p.name for p in paths if p.is_file()])})
                uploaded["excluded_reference_files"] = [p.name for p in skipped]
                save(dest/"upload.json", uploaded)
                if uploaded["errors"]:
                    raise RuntimeError(f"{label}: 업로드 오류 {uploaded['errors']}")
                manifest = request(client, "POST", f"/datasets/{did}/manifests", json={"closing_date": closing})
                record["manifest_id"] = manifest["manifest_id"]
                save(registry_path, registry)
            if "run_id" not in record:
                run = request(client, "POST", "/runs", json={"manifest_id": record["manifest_id"], "opinion": True},
                              headers={"Idempotency-Key": f"full-ui-abc-20261123-{label}-{did}"})
                record["run_id"] = run["run_id"]
                save(registry_path, registry)
            rid = record["run_id"]
            print(f"[{label}] START dataset={did} run={rid}", flush=True)
            previous = None
            while True:
                run = request(client, "GET", f"/runs/{rid}")
                save(dest/"run.json", run)
                stamp = (run["status"], tuple((s["key"], s["status"]) for s in run["steps"]))
                if stamp != previous:
                    print(f"[{label}] {stamp}", flush=True)
                    previous = stamp
                if run["status"] == "Failed":
                    print(f"[{label}] FAILED {run['error']}", flush=True)
                    break
                if run["status"] == "Completed":
                    all_cases = []
                    page = 1
                    while True:
                        got = request(client, "GET", f"/runs/{rid}/cases?page={page}&page_size=100")
                        all_cases.extend(got["items"])
                        if len(all_cases) >= got["total"]:
                            break
                        page += 1
                    save(dest/"cases.json", all_cases)
                    for endpoint in ["monthly", "customers", "activity"]:
                        save(dest/f"{endpoint}.json", request(client, "GET", f"/runs/{rid}/{endpoint}"))
                    save(dest/"dataset.json", request(client, "GET", f"/datasets/{did}"))
                    print(f"[{label}] DONE {run['graph_state']} counts={run['counts']}", flush=True)
                    break
                time.sleep(5)


if __name__ == "__main__":
    main()
