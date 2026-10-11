from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from .models import AgentReviewResponse

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATABASE = PROJECT_ROOT / "outputs" / "agent_reviews.sqlite3"


def _connect() -> sqlite3.Connection:
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS agent_reviews (
            run_id TEXT NOT NULL,
            case_id TEXT NOT NULL,
            case_version INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (run_id, case_id, case_version)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS idempotency_keys (
            idempotency_key TEXT PRIMARY KEY,
            body_hash TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    return connection


def request_hash(canonical_body: str) -> str:
    return sha256(canonical_body.encode("utf-8")).hexdigest()


def get_idempotent_result(key: str, body_hash: str) -> tuple[str, Any]:
    with _connect() as connection:
        row = connection.execute(
            "SELECT body_hash,response_json FROM idempotency_keys WHERE idempotency_key=?", (key,)
        ).fetchone()
    if row is None:
        return "miss", None
    if row["body_hash"] != body_hash:
        return "conflict", None
    return "hit", AgentReviewResponse.model_validate_json(row["response_json"])


def save_review(result: AgentReviewResponse, idempotency_key: str | None = None,
                body_hash: str | None = None) -> None:
    if not result.run_id:
        raise ValueError("저장할 Agent Review에 run_id가 없습니다.")
    payload = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "INSERT INTO agent_reviews (run_id,case_id,case_version,payload_json,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (result.run_id, result.case_id, result.case_version, payload, now, now),
        )
        if idempotency_key and body_hash:
            connection.execute(
                "INSERT INTO idempotency_keys (idempotency_key,body_hash,response_json,created_at) VALUES (?,?,?,?)",
                (idempotency_key, body_hash, payload, now),
            )


def get_review(run_id: str, case_id: str) -> AgentReviewResponse | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT payload_json FROM agent_reviews WHERE run_id=? AND case_id=? ORDER BY case_version DESC LIMIT 1",
            (run_id, case_id),
        ).fetchone()
    if row is None:
        return None
    return AgentReviewResponse.model_validate_json(row["payload_json"])


def record_decision(run_id: str, case_id: str, expected_version: int,
                    decision_value: str, memo: str) -> tuple[str, Any]:
    """Record an accountant decision without changing the accounting work status."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT payload_json FROM agent_reviews WHERE run_id=? AND case_id=? ORDER BY case_version DESC LIMIT 1",
            (run_id, case_id),
        ).fetchone()
        if row is None:
            return "not_found", None
        result = AgentReviewResponse.model_validate_json(row["payload_json"])
        if result.case_version != expected_version:
            return "version_conflict", {"expected_version": expected_version, "latest_version": result.case_version}
        if result.human_decision in {"Approved", "Rejected"}:
            return "already_decided", result
        if result.accounting_review.status != "Review" or result.control_review.disposition != "Pass":
            return "invalid_state", {"status": result.accounting_review.status,
                                     "control": result.control_review.disposition}
        required_action = "Approve" if decision_value == "Approved" else "Reject"
        if required_action not in result.allowed_actions:
            return "invalid_state", {"status": result.accounting_review.status,
                                     "control": result.control_review.disposition}

        updated = result.model_copy(update={
            "human_decision": decision_value,
            # A decision advances only this workflow marker; it never changes
            # accounting Status=Review or posts a journal entry.
            "processing_state": "Completed" if decision_value == "Approved" else "Rework",
            "human_review": {
                "decision": decision_value,
                "case_version": result.case_version,
                "memo": memo,
                "reviewer_id": "local-user",
                "decided_at": now,
            },
            "allowed_actions": (
                [] if decision_value == "Approved" else ["AddEvidence", "CreateRequest"]
            ),
        })
        connection.execute(
            "UPDATE agent_reviews SET payload_json=?,updated_at=? WHERE run_id=? AND case_id=? AND case_version=?",
            (json.dumps(updated.model_dump(mode="json"), ensure_ascii=False), now,
             run_id, case_id, result.case_version),
        )
        return "recorded", updated
