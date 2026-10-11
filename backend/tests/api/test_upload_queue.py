import pytest

from backend.routers.review import ManifestInput, ReviewError, RunInput, create_manifest, get_dataset, start_run
from backend.services import store


def test_reviewed_files_leave_queue_but_remain_available(tmp_path, monkeypatch):
    monkeypatch.setenv("ATECH_STORAGE_DIR", str(tmp_path))
    old = {"file_id": "old", "sha256": "old-hash"}
    new = {"file_id": "new", "sha256": "new-hash"}
    store.put("dataset", "d", {"dataset_id": "d", "closing_date": "2026-12-31", "files": [old, new]})
    store.put("manifest", "m", {"dataset_id": "d", "files": [old]})
    store.put("run", "r", {"dataset_id": "d", "manifest_id": "m", "status": "Completed"})
    dataset = get_dataset("d")
    assert dataset["pending_files"] == [new]
    assert dataset["files"] == [old, new]
    manifest = create_manifest("d", ManifestInput(closing_date="2026-12-31"))
    assert manifest["files"] == [new]
    with pytest.raises(ReviewError) as error:
        start_run(RunInput(manifest_id="m"), "fresh-key")
    assert error.value.code == "ALREADY_REVIEWED"
    store.put("dataset", "d", {**dataset, "files": [old]})
    assert get_dataset("d")["pending_files"] == []
    with pytest.raises(ReviewError) as error:
        create_manifest("d", ManifestInput(closing_date="2026-12-31"))
    assert error.value.code == "INVALID_STATE"
