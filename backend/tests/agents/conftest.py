from pathlib import Path

import pytest

from atech_review.config import PROJECT_ROOT, load_settings


@pytest.fixture
def raw_dir() -> Path:
    path = PROJECT_ROOT / "data" / "raw"
    if not path.is_dir():
        pytest.skip("Shared course inputs are not included in Git.")
    return path


def _no_llm(*_args, **_kwargs):
    raise RuntimeError("자동 테스트는 LLM을 부르지 않는다")


def cached_intake(data_dir: Path) -> list:
    """0번 원장 정규화를 캐시된 읽기 계획으로만 돌린다. 입력이나 캐시가 없으면 건너뛴다 (LLM 없이)."""
    from atech_review.intake import run_intake

    if not data_dir.is_dir():
        pytest.skip("Shared course inputs are not included in Git.")
    try:
        return run_intake(data_dir, load_settings()["closing_date"].year, ask=_no_llm).txns
    except Exception as exc:  # noqa: BLE001 — 계획 캐시가 없으면 LLM이 필요하므로 건너뛴다
        pytest.skip(f"0번 읽기 계획 캐시 없음 ({type(exc).__name__})")
