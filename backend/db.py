"""SQLite persistence layer for customers, accounts, cards, and multi-turn chat history."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from shared.config import settings
from shared.security import (
    compute_email_blind_index,
    decrypt_pii_field,
    dummy_password_verify,
    encrypt_pii_field,
    mask_account_number,
    mask_mobile,
    verify_password,
)


@contextmanager
def get_db_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a WAL-enabled SQLite connection with foreign keys and busy timeout configured."""
    target = db_path if db_path is not None else settings.get_database_path()
    conn = sqlite3.connect(target, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        yield conn
    finally:
        conn.close()


def _format_decimal(raw: str | None) -> str | None:
    if raw is None:
        return None
    return str(Decimal(raw).quantize(Decimal("0.01")))


def authenticate_customer(
    identifier: str,
    password: str,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Authenticate a customer by CIF or email blind index using constant-time password verification."""
    cleaned = identifier.strip()
    if not cleaned or not password:
        return None
    email_idx = compute_email_blind_index(cleaned)
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT cif_number, full_name, email, mobile_number, password_hash, segment
            FROM customers
            WHERE UPPER(cif_number) = UPPER(?) OR email_hash = ?
            """,
            (cleaned, email_idx),
        ).fetchone()
    if row is None:
        # Mitigate email/CIF enumeration timing side-channel
        dummy_password_verify()
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return {
        "cif_number": row["cif_number"],
        "full_name": decrypt_pii_field(row["full_name"]),
        "email": decrypt_pii_field(row["email"]),
        "masked_mobile": mask_mobile(decrypt_pii_field(row["mobile_number"])),
        "segment": row["segment"],
    }


def get_customer_profile(cif_number: str, db_path: Path | None = None) -> dict[str, Any] | None:
    """Fetch decrypted and masked customer profile details for a verified CIF."""
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT cif_number, full_name, email, mobile_number, segment
            FROM customers
            WHERE cif_number = ?
            """,
            (cif_number,),
        ).fetchone()
    if row is None:
        return None
    return {
        "cif_number": row["cif_number"],
        "full_name": decrypt_pii_field(row["full_name"]),
        "email": decrypt_pii_field(row["email"]),
        "masked_mobile": mask_mobile(decrypt_pii_field(row["mobile_number"])),
        "segment": row["segment"],
    }


def get_customer_accounts(cif_number: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Fetch masked accounts for a verified CIF."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT account_id, account_number, account_type, currency, balance, status
            FROM accounts
            WHERE cif_number = ? AND status != 'CLOSED'
            ORDER BY account_id ASC
            """,
            (cif_number,),
        ).fetchall()
    return [
        {
            "account_id": row["account_id"],
            "masked_account_number": mask_account_number(decrypt_pii_field(row["account_number"])),
            "account_type": row["account_type"],
            "currency": row["currency"],
            "balance": _format_decimal(row["balance"]),
            "status": row["status"],
        }
        for row in rows
    ]


def get_customer_cards(cif_number: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Fetch masked card summaries (never plaintext PANs) for a verified CIF."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT card_id, card_type, card_tier, card_last4, credit_limit, status
            FROM cards
            WHERE cif_number = ?
            ORDER BY card_id ASC
            """,
            (cif_number,),
        ).fetchall()
    return [
        {
            "card_id": row["card_id"],
            "card_type": row["card_type"],
            "card_tier": row["card_tier"],
            "card_last4": row["card_last4"],
            "masked_card_number": f"****-****-****-{row['card_last4']}",
            "credit_limit": _format_decimal(row["credit_limit"]),
            "status": row["status"],
        }
        for row in rows
    ]


def save_chat_message(
    cif_number: str,
    session_id: str,
    role: Literal["user", "assistant"],
    content: str,
    metadata: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> int:
    """Persist one encrypted chat turn strictly bound to the authenticated CIF and session_id."""
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta_json = json.dumps(metadata, ensure_ascii=False) if metadata is not None else None
    encrypted_content = encrypt_pii_field(content)
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO chat_messages (cif_number, session_id, role, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (cif_number, session_id, role, encrypted_content, meta_json, now_iso),
        )
        conn.commit()
        return int(cursor.lastrowid)


def get_chat_history(
    cif_number: str,
    session_id: str | None = None,
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Fetch the LATEST `limit` messages for a CIF (and optional session) in chronological order."""
    bounded_limit = max(1, min(limit, 200))
    with get_db_connection(db_path) as conn:
        if session_id:
            rows = conn.execute(
                """
                SELECT id, cif_number, session_id, role, content, metadata_json, created_at
                FROM (
                    SELECT id, cif_number, session_id, role, content, metadata_json, created_at
                    FROM chat_messages
                    WHERE cif_number = ? AND session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (cif_number, session_id, bounded_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, cif_number, session_id, role, content, metadata_json, created_at
                FROM (
                    SELECT id, cif_number, session_id, role, content, metadata_json, created_at
                    FROM chat_messages
                    WHERE cif_number = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (cif_number, bounded_limit),
            ).fetchall()
    messages: list[dict[str, Any]] = []
    for row in rows:
        meta = json.loads(row["metadata_json"]) if row["metadata_json"] else {}
        messages.append(
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "role": row["role"],
                "content": decrypt_pii_field(row["content"]),
                "metadata": meta,
                "created_at": row["created_at"],
            }
        )
    return messages


def list_chat_sessions(cif_number: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """List distinct chat sessions strictly scoped to the verified CIF."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT session_id,
                   COUNT(*) AS message_count,
                   MIN(created_at) AS started_at,
                   MAX(created_at) AS last_activity_at
            FROM chat_messages
            WHERE cif_number = ?
            GROUP BY session_id
            ORDER BY MAX(id) DESC
            """,
            (cif_number,),
        ).fetchall()
    return [
        {
            "session_id": row["session_id"],
            "message_count": row["message_count"],
            "started_at": row["started_at"],
            "last_activity_at": row["last_activity_at"],
        }
        for row in rows
    ]


def get_last_chat_message_id(session_id: str, db_path: Path | None = None) -> int:
    """Return the latest message row ID for a session (or 0 when empty)."""
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM chat_messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return int(row[0]) if row else 0


def delete_chat_messages_after(session_id: str, after_id: int, db_path: Path | None = None) -> int:
    """Delete persisted messages for a session after a checkpoint ID (used for demo retry rollback)."""
    with get_db_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM chat_messages WHERE session_id = ? AND id > ?",
            (session_id, after_id),
        )
        conn.commit()
        return int(cur.rowcount or 0)
