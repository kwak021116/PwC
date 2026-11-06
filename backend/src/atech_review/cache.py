"""To-Be 1·2 결과 캐시 — 같은 입력이면 다시 실행하지 않고(LLM 호출 0회) 저장된 결과를 쓴다.

캐시 키 = 입력 Excel 3개 + 설정·프롬프트(config/*.yaml) + 1·2단계 코드 + 모델명의 해시.
이 중 하나라도 바뀌면 키가 달라져 다시 실행한다. schema.py·main.py는 키에 넣지 않는다
(다음 단계가 고칠 수 있는 파일). 대신 읽을 때 형식 검증에 실패하면 캐시가 없는 것으로 본다.

    cache/stage12/<키>/
      manifest.json             키 구성, 생성 시각, 모델, LLM 사용량, 통계
      01_normalized.json        To-Be 1 정규화 결과 (NormalizedData)
      02_screening_result.json  To-Be 2 결과 = 3단계 입력 (ScreeningResult)
      02_population.json        2-1 모집단 (추적용)
      02_triage.json            행별 판정 원본 (추적용)
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .config import CONFIG_DIR, PROJECT_ROOT
from .schema import NormalizedData, ScreeningResult

CACHE_DIR = PROJECT_ROOT / "cache" / "stage12"
CONFIG_FILES = ("settings.yaml", "columns.yaml", "checklist.yaml", "tasks.yaml", "agents.yaml",
                "cycle_screening.yaml")
STAGE_MODULES = ("normalize.py", "column_mapping.py", "facts.py", "analytics.py", "claims.py",
                 "screening.py", "llm.py", "stage12_graph.py")
SRC_DIR = Path(__file__).resolve().parent
CYCLE_MODULES = tuple(sorted(p.name for p in (SRC_DIR / "cycle_screening").glob("*.py")))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def key_parts(data_dir: Path, files: dict[str, str], engine: str | None = None) -> dict[str, str]:
    """캐시 키를 이루는 항목별 해시 (manifest에 남겨 무엇이 바뀌었는지 볼 수 있게 한다).

    engine을 주지 않으면 settings.yaml의 screening.engine을 쓴다 (handoff와 main이 같은 키를 만든다)."""
    if engine is None:
        from .config import load_settings

        engine = load_settings()["screening"].get("engine", "cycle")
    parts = {f"input/{name}": _sha(data_dir / name) for name in sorted(files.values())}
    parts |= {f"config/{name}": _sha(CONFIG_DIR / name) for name in CONFIG_FILES}
    parts |= {f"code/{name}": _sha(SRC_DIR / name) for name in STAGE_MODULES}
    parts["engine"] = engine
    if engine == "cycle":
        parts |= {f"code/cycle_screening/{name}": _sha(SRC_DIR / "cycle_screening" / name) for name in CYCLE_MODULES}
        parts["screening_model"] = os.environ.get("SCREENING_MODEL", "config")
    parts["model"] = os.environ.get("OPENAI_MODEL", "gpt-4.1-mini")
    return parts


def cache_key(parts: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def load(key: str) -> dict[str, Any] | None:
    """캐시를 읽는다. 없거나 현재 형식과 맞지 않으면 None."""
    return load_dir(CACHE_DIR / key)


def load_dir(d: Path) -> dict[str, Any] | None:
    """캐시·스냅샷 폴더 하나를 읽는다. 없거나 현재 형식과 맞지 않으면 None."""
    try:
        return {
            "data": NormalizedData.model_validate_json((d / "01_normalized.json").read_text(encoding="utf-8")),
            "result": ScreeningResult.model_validate_json(
                (d / "02_screening_result.json").read_text(encoding="utf-8")),
            "manifest": json.loads((d / "manifest.json").read_text(encoding="utf-8")),
            "dir": d,
        }
    except (FileNotFoundError, ValidationError, json.JSONDecodeError):
        return None


def save(key: str, parts: dict[str, str], files: dict[str, Any], usage: dict[str, int], run_id: str) -> Path:
    """실행 결과를 캐시에 쓴다. files는 {파일명: 이미 JSON으로 쓸 수 있는 객체}."""
    d = CACHE_DIR / key
    d.mkdir(parents=True, exist_ok=True)
    for name, obj in files.items():
        (d / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {"key": key, "created": datetime.now().isoformat(timespec="seconds"), "run_id": run_id,
                "model": parts["model"], "usage": usage, "parts": parts}
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return d
