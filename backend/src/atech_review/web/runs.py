"""웹 실행: 그래프를 백그라운드 스레드로 돌리고, 사람 검토에서 멈추면 Case를 만들고,
회계사가 검토를 마감하면 (결정이 모두 있을 때) 재개한다. docs/회계사-검토-흐름.md 4

| 실행 상태 (`status`) | 그래프 (`graph_state`) | 뜻 |
| --- | --- | --- |
| Running | Running | 0·1·2번·의견 생성 진행 중 |
| Completed | WaitingHuman | 사람 검토에서 멈춤 (Case 목록·결정 가능) |
| Completed | Saving → Saved | 검토 마감 → 재개 → 저장 끝 |
| Failed | Failed | 예외 (서버가 꺼져 중단된 실행 포함) |

체크포인트는 SQLite(`outputs/web/checkpoints.sqlite3`)라서 서버를 다시 켜도 사람 검토에서 멈춘 실행을 재개할 수 있다.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from ..graph.pipeline import build_graph, serializer
from . import adapter, store

STEPS = [("normalize", "원장 정규화", "Code"), ("match", "계약·증빙 매칭", "AI"),
         ("review", "계약·증빙 검토", "AI"), ("handoff", "검토 결과 인계", "Code"),
         ("opinion", "검토 의견 생성", "AI"), ("hitl", "회계사 검토 대기", "Workflow"),
         ("save", "결과 저장", "Workflow")]


def now() -> str:
    return datetime.now(UTC).isoformat()


@cache
def graph():
    con = sqlite3.connect(store.root() / "checkpoints.sqlite3", check_same_thread=False)
    return build_graph(checkpointer=SqliteSaver(con, serde=serializer()))


def _config(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}}


def _waiting_queue(snap: Any) -> list[dict] | None:
    """사람 검토(interrupt)에서 멈춰 있으면 그 목록, 아니면 None."""
    for task in snap.tasks:
        if task.interrupts:
            return task.interrupts[0].value["queue"]
    return None


def log(run_id: str, message: str) -> None:
    with store.LOCK:
        items = store.get("activity", run_id) or []
        items.insert(0, {"activity_id": os.urandom(8).hex(), "run_id": run_id, "occurred_at": now(),
                         "message": message, "actor": "server"})
        store.put("activity", run_id, items)


def new_run(dataset: dict, manifest: dict, opinion: bool) -> dict:
    run_id = "run-" + os.urandom(8).hex()
    work = store.root() / "runs" / run_id
    inputs = work / "INPUT"
    inputs.mkdir(parents=True)
    for f in manifest["files"]:
        source = store.get("file", f["file_id"])
        shutil.copy2(source["path"], inputs / source["name"])
    return {"run_id": run_id, "dataset_id": dataset["dataset_id"], "manifest_id": manifest["manifest_id"],
            "source_mode": "LiveAnalysis", "status": "Running", "graph_state": "Running", "opinion": opinion,
            "started_at": now(), "finished_at": None, "completed_stage": None, "counts": {}, "error": None,
            "retryable": False, "data_dir": str(inputs), "out_dir": str(work / "result"),
            "steps": [{"key": k, "label": label, "role": role, "status": "Queued", "message": "", "attempt": 1}
                      for k, label, role in STEPS]}


def _update(run_id: str, **changes: Any) -> dict:
    with store.LOCK:
        run = store.get("run", run_id)
        run.update(changes)
        return store.put("run", run_id, run)


def _step(run_id: str, node: str) -> None:
    with store.LOCK:
        run = store.get("run", run_id)
        keys = [s["key"] for s in run["steps"]]
        if node not in keys:
            return
        k = keys.index(node)
        if node == "opinion":
            # 의견 생성은 Case마다 따로 끝난다 (Case 하나가 끝날 때마다 이 갱신이 온다). 전부 끝난 시점은
            # 그래프가 사람 검토에서 멈출 때(settle)라, 여기서는 의견 생성을 진행 중으로만 둔다
            for i, s in enumerate(run["steps"]):
                if i < k and s["status"] in ("Queued", "Running"):
                    s["status"] = "Completed"
                elif i == k:
                    s["status"] = "Running"
            store.put("run", run_id, run)
            return
        for i, s in enumerate(run["steps"]):
            if i <= k and s["status"] in ("Queued", "Running"):
                s["status"] = "Skipped" if s["key"] == "opinion" and i < k and node != "opinion" else "Completed"
            elif i == k + 1 and s["status"] == "Queued":
                s["status"] = "Running"
        store.put("run", run_id, run)


def _drive(run_id: str, inp: Any) -> None:
    try:
        for update in graph().stream(inp, _config(run_id), stream_mode="updates"):
            for node in update:
                _step(run_id, node)
        settle(run_id)
    except Exception as exc:  # noqa: BLE001 — 실패는 실행 기록으로 남기고 화면에 보여 준다
        with store.LOCK:
            run = store.get("run", run_id)
            for s in run["steps"]:
                if s["status"] == "Running":
                    s["status"] = "Failed"
            run.update(status="Failed", graph_state="Failed", finished_at=now(),
                       error={"code": "ANALYSIS_FAILED", "message": f"{type(exc).__name__}: {exc}"[:500],
                              "details": {}, "retryable": False})
            store.put("run", run_id, run)
        log(run_id, f"실행 실패 · {type(exc).__name__}")


def start(run: dict) -> None:
    from ..graph.pipeline import initial_state

    state = initial_state(Path(run["data_dir"]), run["opinion"])
    state.update(run_id=run["run_id"], out_dir=run["out_dir"])
    with store.LOCK:
        r = store.get("run", run["run_id"])
        r["steps"][0]["status"] = "Running"
        store.put("run", run["run_id"], r)
    log(run["run_id"], "전체 검토 시작")
    threading.Thread(target=_drive, args=(run["run_id"], state), daemon=True).start()


def settle(run_id: str) -> dict:
    """그래프가 멈췄거나 끝났을 때: Case·원장·건수를 만들어 저장한다."""
    snap = graph().get_state(_config(run_id))
    state = snap.values
    pending = _waiting_queue(snap)
    waiting = pending is not None
    queue = pending if waiting else state.get("queue", [])
    run = store.get("run", run_id)
    dataset = store.get("dataset", run["dataset_id"])
    decisions = store.get("decisions", run_id) or {}
    cases = [adapter.case_dto(i, state, run, dataset["files"], decisions, waiting)
             for i in adapter.items(state, queue)]
    store.put("cases", run_id, cases)
    store.put("ledgers", run_id, [t.model_dump(mode="json") for t in state.get("txns", [])])
    with store.LOCK:
        run = store.get("run", run_id)
        for s in run["steps"]:
            if s["key"] == "hitl":
                s["status"] = "Running" if waiting else "Completed"
                s["message"] = f"검토 {len(queue)}건" if waiting else ""
            elif s["key"] == "save":
                s["status"] = "Queued" if waiting else "Completed"
            elif s["status"] in ("Queued", "Running"):
                # 의견 생성은 Case 결과가 있으면 끝난 것이고, 없으면(Case 없음·끔) 건너뛴 것이다
                s["status"] = ("Completed" if state.get("agent_results") else "Skipped") if s["key"] == "opinion" \
                    else "Completed"
        run.update(status="Completed", graph_state="WaitingHuman" if waiting else "Saved",
                   finished_at=run["finished_at"] or now(), completed_stage="hitl" if waiting else "save",
                   counts=adapter.counts(state, cases), file_roles=adapter.file_roles(state))
        store.put("run", run_id, run)
    log(run_id, f"회계사 검토 대기 · {len(queue)}건" if waiting else "결정 반영 · 결과 저장 완료")
    return run


def decide(run_id: str, case_id: str, decision: str, memo: str) -> dict:
    """결정 저장만 한다. 그래프 재개(결과 저장)는 검토 마감 때 (close)."""
    with store.LOCK:
        decisions = store.get("decisions", run_id) or {}
        decisions[case_id] = {"decision": decision, "memo": memo, "decided_at": now()}
        store.put("decisions", run_id, decisions)
    log(run_id, f"{case_id} · 회계사 {'승인' if decision == 'Approved' else '반려'}")
    return settle(run_id)


def close(run_id: str) -> dict | None:
    """검토 마감: 사람 검토 목록의 모든 항목에 결정이 있으면 그래프를 재개해 저장한다 (백그라운드).
    → 갱신된 실행 기록, 결정이 빠졌으면 None."""
    return _resume(run_id)


def _resume(run_id: str) -> dict | None:
    """멈춘 그래프의 사람 검토 목록에 결정이 모두 있으면 재개한다 → 갱신된 실행 기록, 아니면 None."""
    snap = graph().get_state(_config(run_id))
    queue = _waiting_queue(snap)
    decisions = store.get("decisions", run_id) or {}
    if queue is None and snap.next:  # 사람 검토는 지났고 저장 전에 멈춤 → 이어서 실행
        threading.Thread(target=_drive, args=(run_id, None), daemon=True).start()
        return _update(run_id, graph_state="Saving")
    if not queue or not all(q["id"] in decisions for q in queue):
        return None
    run = _update(run_id, graph_state="Saving")
    resume = {q["id"]: decisions[q["id"]]["decision"] for q in queue}
    threading.Thread(target=_drive, args=(run_id, Command(resume=resume)), daemon=True).start()
    return run


def recover() -> None:
    """서버가 꺼질 때 진행 중이던 실행은 이어 갈 스레드가 없다 → 실패로 표시 (사람 검토 대기는 그대로).
    끝난 실행은 Case를 지금 코드로 다시 만든다 (refresh_cases)."""
    for run in store.all_records("run"):
        if run["status"] == "Completed" and run.get("graph_state") in ("WaitingHuman", "Saved"):
            try:
                refresh_cases(run["run_id"])
            except Exception:  # noqa: BLE001 — 체크포인트가 없는 이전 실행은 저장된 Case 그대로
                pass
        if run.get("graph_state") == "Saving":  # 재개 도중 꺼짐: 결정은 저장돼 있으므로 다시 재개
            _resume(run["run_id"])
        elif run["status"] == "Running":
            # 그래프는 회계사 검토 대기까지 갔는데 결과 정리(settle) 전에 멈춘 실행은 결과를 살린다
            if _reached_review(run["run_id"]):
                try:
                    settle(run["run_id"])
                    log(run["run_id"], "서버 재시작 · 회계사 검토 대기 결과를 복구함")
                    continue
                except Exception:  # noqa: BLE001 — 복구하지 못하면 기존처럼 중단으로 표시
                    pass
            _update(run["run_id"], status="Failed", graph_state="Failed", finished_at=now(),
                    error={"code": "INTERRUPTED", "message": "서버가 다시 시작되어 실행이 중단되었습니다.",
                           "details": {}, "retryable": False})


def refresh_cases(run_id: str) -> None:
    """끝난 실행의 Case·건수를 지금 코드로 다시 만든다 (그래프·결정은 그대로). 서버 시작 때:
    화면 변환(adapter)이 바뀌면 이전 실행에도 반영된다 (예: 정상 종결 계약)."""
    snap = graph().get_state(_config(run_id))
    state = snap.values
    if not state.get("review"):
        return
    pending = _waiting_queue(snap)
    waiting = pending is not None
    queue = pending if waiting else state.get("queue", [])
    run = store.get("run", run_id)
    dataset = store.get("dataset", run["dataset_id"])
    decisions = store.get("decisions", run_id) or {}
    cases = [adapter.case_dto(i, state, run, dataset["files"], decisions, waiting)
             for i in adapter.items(state, queue)]
    with store.LOCK:
        store.put("cases", run_id, cases)
        run = store.get("run", run_id)
        run["counts"] = adapter.counts(state, cases)
        store.put("run", run_id, run)


def _reached_review(run_id: str) -> bool:
    """체크포인트상 사람 검토 대기(interrupt)에 도달했는가."""
    try:
        return _waiting_queue(graph().get_state(_config(run_id))) is not None
    except Exception:  # noqa: BLE001 — 체크포인트를 못 읽으면 기존처럼 실패로 둔다
        return False
