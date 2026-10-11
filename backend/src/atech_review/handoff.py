"""3단계(Evidence Review) 이후에서 To-Be 1·2 결과를 받아 쓰는 진입점.

    from atech_review.handoff import load_stage12

    s12 = load_stage12()                 # 고정 스냅샷 중 하나를 무작위로 (LLM 호출 0회)
    s12 = load_stage12(pick=2)           # 2번 스냅샷 고정 (디버깅·재현용)
    s12 = load_stage12(seed=7)           # 시드로 고르기 (같은 시드 = 같은 스냅샷)
    s12 = load_stage12(source="cache")   # 현재 코드·입력 기준 해시 캐시 (없으면 실행)
    s12 = load_stage12(source="run")     # 항상 실제 실행 (최종 시연·5주차 테스트용)

    s12.result.cases                     # 3단계가 검토할 Case (우선순위 → 금액 순)
    s12.data.sales                       # 정규화된 매출원장 (Code 계산용)

스냅샷(snapshots/stage12/<데이터 폴더명>/run*/)은 같은 입력으로 실제 실행한 결과를 고정해 둔 것이다.
AI 가지치기는 실행마다 조금 다르므로 여러 개를 두고 골라 쓴다. 스냅샷이 없는 데이터(변형 데이터 등)는
해시 캐시를 쓰고, 캐시도 없으면 한 번 실행한다 (cache.py).

스냅샷 만들기 (실행 1회당 약 2만 토큰):
    uv run python -m atech_review.handoff --make-snapshots 3
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv

from . import cache
from .config import PROJECT_ROOT, load_settings
from .schema import NormalizedData, ScreeningResult

SNAPSHOT_DIR = PROJECT_ROOT / "snapshots" / "stage12"
SNAPSHOT_FILES = ("manifest.json", "01_normalized.json", "02_screening_result.json", "02_population.json",
                  "02_triage.json")


@dataclass
class Stage12:
    data: NormalizedData  # To-Be 1: 정규화 원장·재무요약·대사 결과 (전표마다 원본 파일·시트·행 출처)
    result: ScreeningResult  # To-Be 2: 3단계로 넘기는 Case 목록
    manifest: dict[str, Any]  # 키 구성, 생성 시각, 모델, LLM 사용량
    source: str  # "snapshot:<이름>" / "cache" / "run"
    stale: list[str]  # 스냅샷이 만들어진 뒤 바뀐 입력·설정·코드 (비어 있으면 현재와 같음)


def _resolve(data_dir: str | Path | None) -> tuple[Path, dict[str, Any]]:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    settings = load_settings()
    return (PROJECT_ROOT / (data_dir or settings["data_dir"])).resolve(), settings


def snapshots(data_path: Path) -> list[Path]:
    return sorted(p for p in (SNAPSHOT_DIR / data_path.name).glob("run*") if (p / "manifest.json").exists())


def _changed(manifest: dict[str, Any], current: dict[str, str]) -> list[str]:
    before = manifest.get("parts", {})
    return sorted(k for k in set(before) | set(current) if before.get(k) != current.get(k))


def load_stage12(data_dir: str | Path | None = None, source: Literal["snapshot", "cache", "run"] = "snapshot",
                 pick: int | None = None, seed: int | None = None) -> Stage12:
    """To-Be 1·2 결과를 돌려준다.

    source="snapshot": 고정 스냅샷 중 pick번(1부터)을, 없으면 seed로 무작위로 고른다. 이 데이터의 스냅샷이 없으면
                       "cache"로 넘어간다. 스냅샷 이후 바뀐 입력·코드가 있으면 stale에 담고 경고만 한다.
    source="cache":    현재 입력·설정·코드·모델의 해시 캐시. 없으면 한 번 실행해 저장한다.
    source="run":      항상 실제로 실행한다.
    """
    data_path, settings = _resolve(data_dir)
    parts = cache.key_parts(data_path, settings["files"])

    if source == "snapshot" and (runs := snapshots(data_path)):
        chosen = runs[pick - 1] if pick else random.Random(seed).choice(runs)
        hit = cache.load_dir(chosen)
        if hit is None:
            raise RuntimeError(f"스냅샷 {chosen}을 현재 schema로 읽을 수 없습니다. 스냅샷을 다시 만드세요.")
        stale = _changed(hit["manifest"], parts)
        if stale:
            print(f"[알림] 스냅샷 {chosen.name} 이후 바뀐 항목이 있습니다 (다시 실행하지 않음): {', '.join(stale)}",
                  file=sys.stderr)
        return Stage12(hit["data"], hit["result"], hit["manifest"], f"snapshot:{chosen.name}", stale)

    key = cache.cache_key(parts)
    if source != "run" and (hit := cache.load(key)):
        return Stage12(hit["data"], hit["result"], hit["manifest"], "cache", [])

    from .main import main

    main(["--data-dir", str(data_path), "--refresh"])
    hit = cache.load(key)
    if hit is None:
        raise RuntimeError("1·2단계 실행 후 결과를 읽지 못했습니다. outputs/runs/의 run_log.json을 확인하세요.")
    return Stage12(hit["data"], hit["result"], hit["manifest"], "run", [])


def make_snapshots(n: int, data_dir: str | Path | None = None) -> list[Path]:
    """실제로 n번 실행해 각 결과를 스냅샷으로 고정한다 (기존 스냅샷은 지우고 새로 만든다)."""
    data_path, _ = _resolve(data_dir)
    target = SNAPSHOT_DIR / data_path.name
    if target.exists():
        shutil.rmtree(target)
    made = []
    for i in range(1, n + 1):
        s12 = load_stage12(data_path, source="run")
        dest = target / f"run{i}"
        dest.mkdir(parents=True)
        src = cache.CACHE_DIR / s12.manifest["key"]
        for name in SNAPSHOT_FILES:
            shutil.copy2(src / name, dest / name)
        made.append(dest)
        st = s12.result.stats
        print(f"[스냅샷] {dest.relative_to(PROJECT_ROOT)} — Case {st['cases']}건, "
              f"거래처 {st['counterparties_with_cases']}곳", flush=True)
    summary = [{"name": p.name, **json.loads((p / "02_screening_result.json").read_text(encoding="utf-8"))["stats"]}
               for p in made]
    (target / "index.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return made


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="To-Be 1·2 스냅샷 만들기")
    ap.add_argument("--make-snapshots", type=int, required=True, metavar="N")
    ap.add_argument("--data-dir")
    args = ap.parse_args()
    make_snapshots(args.make_snapshots, args.data_dir)
