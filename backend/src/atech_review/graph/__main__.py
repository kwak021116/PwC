"""전체 그래프 실행.

    python -m atech_review.graph --data-dir data\\raw                 # 0·1·2번 → 의견 생성 → 사람 검토 → 저장
    python -m atech_review.graph --data-dir data\\raw --no-opinion   # 의견 생성 입력까지만 (CrewAI 비용 없음)
    python -m atech_review.graph --data-dir data\\raw --decisions d.json  # 사람 검토 결정을 넣어 재개

사람 검토가 필요하면 그래프가 멈춘다(interrupt). 결정 파일이 없으면 모두 "보류"로 재개해 저장까지 마친다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from langgraph.types import Command

from .pipeline import build_graph, initial_state


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="결산검토 전체 그래프 (LangGraph)")
    p.add_argument("--data-dir", required=True, help="원장·PDF가 있는 입력 폴더 (평가자 전용 폴더는 넣지 않는다)")
    p.add_argument("--no-opinion", action="store_true", help="의견 생성(3·4번 CrewAI)을 부르지 않음")
    p.add_argument("--decisions", type=Path, help="사람 검토 결정 JSON {id: Approved|Rejected|Deferred}")
    args = p.parse_args(argv)

    graph = build_graph()
    state = initial_state(Path(args.data_dir).resolve(), not args.no_opinion)
    config = {"configurable": {"thread_id": state["run_id"]}}
    graph.invoke(state, config)
    snapshot = graph.get_state(config)
    if snapshot.next:  # hitl에서 멈춤
        queue = snapshot.tasks[0].interrupts[0].value["queue"]
        print(f"사람 검토 대기 {len(queue)}건")
        decisions = json.loads(args.decisions.read_text(encoding="utf-8")) if args.decisions else \
            {q["id"]: "Deferred" for q in queue}
        graph.invoke(Command(resume=decisions), config)
    out = Path(state["out_dir"])
    print((out / "summary.json").read_text(encoding="utf-8"))
    print(f"출력: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
