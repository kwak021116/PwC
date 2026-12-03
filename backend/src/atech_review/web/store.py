"""웹 기록 저장 (SQLite 한 표). 업로드 원본·실행 결과·체크포인트는 `outputs/web/`에 두고 Git에서 뺀다."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

from ..config import PROJECT_ROOT

LOCK = RLock()


def root() -> Path:
    path = Path(os.environ.get("ATECH_WEB_DIR", PROJECT_ROOT / "outputs" / "web")).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _connection():
    con = sqlite3.connect(root() / "web.sqlite3", timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT, id TEXT, value TEXT, PRIMARY KEY(kind, id))")
    try:
        with con:
            yield con
    finally:
        con.close()


def put(kind: str, key: str, value: Any) -> Any:
    with LOCK, _connection() as con:
        con.execute("INSERT OR REPLACE INTO records VALUES (?,?,?)",
                    (kind, key, json.dumps(value, ensure_ascii=False, default=str)))
    return value


def get(kind: str, key: str) -> Any:
    with LOCK, _connection() as con:
        row = con.execute("SELECT value FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def delete(kind: str, key: str) -> None:
    with LOCK, _connection() as con:
        con.execute("DELETE FROM records WHERE kind=? AND id=?", (kind, key))


def all_records(kind: str) -> list[Any]:
    with LOCK, _connection() as con:
        rows = con.execute("SELECT value FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)).fetchall()
    return [json.loads(r[0]) for r in rows]
