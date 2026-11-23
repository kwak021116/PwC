"""평가 실행의 명시적 데이터 위치. 분석 코드나 프롬프트는 이 모듈을 사용하지 않는다."""
from __future__ import annotations

import json
import os
import unicodedata
from pathlib import Path

# 세트의 INPUT 폴더에 함께 있지만 실행 입력이 아닌 참조 파일 (거래-증빙 연결표·문서 목록).
# 실제 고객 자료에는 없는 평가용 메타데이터이므로 업로드·실행 폴더에 넣지 않는다.
DEFAULT_EXCLUDED_INPUTS = ("거래_증빙연결.csv", "문서목록.csv")


def dataset_roots() -> dict[str, Path]:
    """ATECH_EVAL_DATASETS JSON의 label → 세트 루트. 입력과 정답은 별도 하위 폴더다."""
    raw = json.loads(os.environ.get("ATECH_EVAL_DATASETS", "{}"))
    if not isinstance(raw, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in raw.items()):
        raise ValueError("ATECH_EVAL_DATASETS는 세트 이름과 폴더 경로의 JSON 객체여야 합니다.")
    return {label: Path(path).expanduser().resolve() for label, path in raw.items()}


def selected_labels(roots: dict[str, Path]) -> list[str]:
    raw = os.environ.get("ATECH_EVAL_LABELS")
    if not raw:
        labels = list(roots) or list("ABC")
    elif raw in roots:
        labels = [raw]
    elif "," in raw:
        labels = raw.split(",")
    elif all(label in "ABCD" for label in raw):
        labels = list(raw)  # 기존 환경변수 ABC 표기와 호환
    else:
        labels = [raw]
    if not labels or any(not label or not all(c.isalnum() or c in "_-" for c in label) for label in labels):
        raise ValueError("평가 세트 이름은 문자·숫자·밑줄·하이픈만 사용할 수 있습니다.")
    return list(dict.fromkeys(labels))


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def excluded_inputs() -> set[str]:
    """ATECH_EVAL_EXCLUDE_INPUTS(쉼표 구분)로 바꿀 수 있다. 빈 문자열이면 아무것도 제외하지 않는다."""
    raw = os.environ.get("ATECH_EVAL_EXCLUDE_INPUTS")
    names = DEFAULT_EXCLUDED_INPUTS if raw is None else [n.strip() for n in raw.split(",") if n.strip()]
    return {_nfc(n) for n in names}


def split_inputs(paths, excluded: set[str] | None = None) -> tuple[list, list]:
    """(실행 입력, 제외한 참조 파일). macOS 파일명(NFD)도 같은 이름으로 비교한다."""
    excluded = excluded_inputs() if excluded is None else excluded
    used, skipped = [], []
    for p in paths:
        (skipped if _nfc(Path(p).name) in excluded else used).append(p)
    return used, skipped
