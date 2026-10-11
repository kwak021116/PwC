"""Local SQLite persistence; uploaded originals and results stay outside Git."""

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

ROOT = Path(__file__).resolve().parents[1]
LOCK = RLock()


def storage_root():
    path = Path(os.environ.get("ATECH_STORAGE_DIR", ROOT.parent / "outputs" / "ui")).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def connection():
    con = sqlite3.connect(storage_root() / "review.sqlite3", timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT, id TEXT, value TEXT, PRIMARY KEY(kind,id))")
    try:
        with con:
            yield con
    finally:
        con.close()


def put(kind, key, value):
    with LOCK, connection() as con:
        con.execute(
            "INSERT OR REPLACE INTO records VALUES (?,?,?)",
            (kind, key, json.dumps(value, ensure_ascii=False)),
        )
    return value


def get(kind, key):
    with LOCK, connection() as con:
        row = con.execute("SELECT value FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def all_records(kind):
    with LOCK, connection() as con:
        rows = con.execute("SELECT value FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)).fetchall()
    return [json.loads(row[0]) for row in rows]
