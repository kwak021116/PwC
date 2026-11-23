"""평가 실행의 명시적 데이터 위치. 분석 코드나 프롬프트는 이 모듈을 사용하지 않는다."""
from __future__ import annotations

import json
import os
from pathlib import Path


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
