"""사람 검토에서 멈춘 웹 실행을 score_review.py가 읽는 폴더(summary·1번·2번 결과)로 꺼낸다 (평가 전용, LLM 호출 없음).

    cd backend
    uv run --no-sync python ../tools/evaluation/dump_for_score.py <run_id> <세트 루트> <출력 폴더>

웹 실행은 회계사 결정 전에는 결과 파일을 저장하지 않으므로 체크포인트에서 직접 읽는다.
웹 DB가 기본 위치(outputs/web)가 아니면 ATECH_WEB_DIR을 지정한다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from atech_review.web import runs


def main() -> int:
    run_id, dataset, out = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3])
    state = runs.graph().get_state({"configurable": {"thread_id": run_id}}).values
    if "review" not in state:
        print(f"체크포인트에 2번 결과가 없음: {run_id}")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    # data_dir은 정답(평가자전용)이 옆에 있는 원래 세트를 가리켜야 채점할 수 있다
    for name, value in {"summary.json": {"run_id": run_id, "data_dir": str(dataset / "INPUT")},
                        "1_matching_result.json": state["matching"],
                        "2_contract_review_result.json": state["review"]}.items():
        value = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
        (out / name).write_text(json.dumps(value, ensure_ascii=False, default=str), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
