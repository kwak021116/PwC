"""To-Be 1·2 결과 캐시: 같은 입력이면 같은 키, 무엇이든 바뀌면 다른 키. LLM을 호출하지 않는다."""

import shutil

from atech_review import cache
from atech_review.analytics import build_population
from atech_review.config import PROJECT_ROOT
from atech_review.schema import RowRecord
from atech_review.screening import build_rows, finalize
from llm_runtime import load_llm_settings


def test_key_is_stable_and_tracks_inputs(settings, tmp_path, monkeypatch):
    raw = tmp_path / "inputs"
    raw.mkdir()
    for name in settings["files"].values():
        (raw / name).write_bytes(b"synthetic cache input")
    parts = cache.key_parts(raw, settings["files"])
    assert cache.cache_key(parts) == cache.cache_key(cache.key_parts(raw, settings["files"]))
    assert any(k.startswith("input/") for k in parts) and any(k.startswith("code/") for k in parts)

    copy = tmp_path / "raw"
    shutil.copytree(raw, copy)
    name = settings["files"]["sales_ledger"]
    (copy / name).write_bytes((copy / name).read_bytes() + b"\0")  # 원장이 바뀌면 키가 바뀐다
    assert cache.cache_key(cache.key_parts(copy, settings["files"])) != cache.cache_key(parts)

    assert "config/llm.yaml" in parts  # LLM 설정 파일이 바뀌면 키가 바뀐다
    other = load_llm_settings().model_copy(update={"model": "other-model"})
    monkeypatch.setattr(cache, "load_llm_settings", lambda: other)  # 모델이 바뀌어도 키가 바뀐다
    assert cache.cache_key(cache.key_parts(raw, settings["files"])) != cache.cache_key(parts)


def test_save_and_load_roundtrip(data, ctx, index, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path)
    population = build_population(data, index, settings["screening"]["procedures"])
    records = [RowRecord(row=r, decided_by="Code") for r in build_rows(population, index)]
    result = finalize(population, records, ctx, data, index)
    files = {"01_normalized.json": data.model_dump(mode="json"),
             "02_screening_result.json": result.model_dump(mode="json")}
    cache.save("k1", {"model": "m"}, files, {"prompt_tokens": 1}, "run")

    hit = cache.load("k1")
    assert hit and hit["manifest"]["model"] == "m"
    assert hit["result"].model_dump(mode="json") == files["02_screening_result.json"]
    assert hit["data"].model_dump(mode="json") == files["01_normalized.json"]
    assert cache.load("missing") is None
    (tmp_path / "k1" / "02_screening_result.json").write_text("{}", encoding="utf-8")
    assert cache.load("k1") is None  # 형식이 맞지 않으면 캐시가 없는 것으로 본다


# ── 고정 스냅샷 (snapshots/stage12/) ──────────────────────────────────
def test_snapshot_pick_seed_and_stale(settings, monkeypatch):
    import pytest

    from atech_review import handoff

    raw = PROJECT_ROOT / settings["data_dir"]
    runs = handoff.snapshots(raw)
    if not runs:
        pytest.skip("스냅샷이 없음 (python -m atech_review.handoff --make-snapshots N)")
    for i, run in enumerate(runs, 1):
        s12 = handoff.load_stage12(source="snapshot", pick=i)
        assert s12.source == f"snapshot:{run.name}" and s12.result.cases and s12.data.sales
    a = handoff.load_stage12(seed=3)
    assert handoff.load_stage12(seed=3).source == a.source  # 같은 시드 = 같은 스냅샷

    parts = cache.key_parts(raw, settings["files"])
    monkeypatch.setattr(cache, "key_parts", lambda *_: parts | {"model": "changed"})
    assert "model" in handoff.load_stage12(pick=1).stale  # 바뀐 항목은 알리되 다시 실행하지 않는다
