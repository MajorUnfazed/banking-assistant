"""SQLite persistence layer for customers, accounts, cards, and multi-turn chat history."""

import json
import sqlite3
import time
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
    get_logger,
    is_pii_encrypted,
    mask_account_number,
    mask_mobile,
    verify_password,
)

logger = get_logger("horizon.db")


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
            "balance": _format_decimal(decrypt_pii_field(row["balance"])),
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
            "credit_limit": (
                _format_decimal(decrypt_pii_field(row["credit_limit"]))
                if row["credit_limit"] is not None
                else None
            ),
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
    encrypted_meta = encrypt_pii_field(meta_json) if meta_json is not None else None
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO chat_messages (cif_number, session_id, role, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (cif_number, session_id, role, encrypted_content, encrypted_meta, now_iso),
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
        decrypted_meta = decrypt_pii_field(row["metadata_json"]) if row["metadata_json"] else None
        meta = json.loads(decrypted_meta) if decrypted_meta else {}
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


def _migrate_plain_columns(
    conn: sqlite3.Connection,
    table: str,
    pk_col: str,
    cols: tuple[str, ...],
) -> int:
    """Encrypt any non-`enc:v1:` non-null text column values in one table."""
    select_cols = ", ".join((pk_col, *cols))
    rows = conn.execute(f"SELECT {select_cols} FROM {table}").fetchall()
    updated = 0
    for row in rows:
        updates: dict[str, str] = {}
        for col in cols:
            val = row[col]
            if val is not None and not is_pii_encrypted(str(val)):
                updates[col] = encrypt_pii_field(str(val))
        if updates:
            set_sql = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE {table} SET {set_sql} WHERE {pk_col} = ?",
                (*updates.values(), row[pk_col]),
            )
            updated += 1
    return updated


def ensure_db_schema_migrated(db_path: Path | None = None) -> dict[str, int]:
    """Idempotently migrate legacy sandbox SQLite databases in-place inside a single transaction.

    Ensures `revoked_tokens` table and `customers.email_hash` exist, backfills missing
    email blind indexes, and encrypts any unencrypted PII/financial/chat columns.
    """
    counts: dict[str, int] = {
        "customers": 0,
        "accounts": 0,
        "cards": 0,
        "transactions": 0,
        "chat_messages": 0,
    }
    target = db_path if db_path is not None else settings.get_database_path()
    if not target.exists():
        return counts

    with get_db_connection(target) as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if not tables:
            return counts

        had_existing_customers = "customers" in tables
        existing_valid_floor: int | None = None
        if "revocation_meta" in tables:
            meta_row = conn.execute(
                "SELECT meta_value FROM revocation_meta WHERE meta_key = 'min_valid_iat' LIMIT 1"
            ).fetchone()
            if meta_row is not None:
                raw_floor = str(meta_row["meta_value"] if isinstance(meta_row, sqlite3.Row) else meta_row[0]).strip()
                if raw_floor.isdigit():
                    existing_valid_floor = int(raw_floor)

        revocation_recovery_needed = had_existing_customers and (
            ("revoked_tokens" not in tables)
            or ("revocation_meta" not in tables)
            or (existing_valid_floor is None)
        )

        conn.execute("BEGIN")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS revoked_tokens (
                    token_hash TEXT PRIMARY KEY,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_revoked_expires ON revoked_tokens(expires_at)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS revocation_meta (
                    meta_key TEXT PRIMARY KEY,
                    meta_value TEXT NOT NULL
                )
                """
            )
            sleep_until_ts: int | None = None
            if revocation_recovery_needed:
                now_floor = int(time.time()) + 1
                target_floor = (
                    max(now_floor, existing_valid_floor) if existing_valid_floor is not None else now_floor
                )
                logger.critical(
                    "Revocation store or min_valid_iat watermark missing/invalid on an existing database; "
                    "enforcing monotonic min_valid_iat=%d.",
                    target_floor,
                )
                if existing_valid_floor is None or target_floor > existing_valid_floor:
                    conn.execute(
                        """
                        INSERT INTO revocation_meta (meta_key, meta_value) VALUES ('min_valid_iat', ?)
                        ON CONFLICT(meta_key) DO UPDATE SET meta_value = excluded.meta_value
                        WHERE trim(revocation_meta.meta_value) = ''
                           OR GLOB('*[^0-9]*', trim(revocation_meta.meta_value))
                           OR CAST(excluded.meta_value AS INTEGER) > CAST(revocation_meta.meta_value AS INTEGER)
                        """,
                        (str(target_floor),),
                    )
                if existing_valid_floor is None or now_floor > existing_valid_floor:
                    sleep_until_ts = now_floor
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO revocation_meta (meta_key, meta_value) VALUES ('min_valid_iat', '0')"
                )

            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_revocation_meta_monotonic_update
                BEFORE UPDATE ON revocation_meta
                WHEN OLD.meta_key = 'min_valid_iat'
                     AND (
                         NEW.meta_key != 'min_valid_iat'
                         OR trim(NEW.meta_value) = ''
                         OR GLOB('*[^0-9]*', trim(NEW.meta_value))
                         OR CAST(NEW.meta_value AS INTEGER) < CAST(OLD.meta_value AS INTEGER)
                     )
                BEGIN
                    SELECT RAISE(ABORT, 'min_valid_iat cannot decrease');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_revocation_meta_no_delete
                BEFORE DELETE ON revocation_meta
                WHEN OLD.meta_key = 'min_valid_iat'
                BEGIN
                    SELECT RAISE(ABORT, 'min_valid_iat cannot be deleted');
                END
                """
            )

            if "customers" in tables:
                cust_cols = {
                    row["name"] for row in conn.execute("PRAGMA table_info(customers)").fetchall()
                }
                if "email_hash" not in cust_cols:
                    conn.execute("ALTER TABLE customers ADD COLUMN email_hash TEXT")
                cust_rows = conn.execute(
                    "SELECT cif_number, full_name, email, email_hash, mobile_number FROM customers"
                ).fetchall()
                for row in cust_rows:
                    dec_email = decrypt_pii_field(row["email"])
                    expected_hash = compute_email_blind_index(dec_email)
                    new_name = row["full_name"] if is_pii_encrypted(row["full_name"]) else encrypt_pii_field(row["full_name"])
                    new_email = row["email"] if is_pii_encrypted(row["email"]) else encrypt_pii_field(row["email"])
                    new_mobile = row["mobile_number"] if is_pii_encrypted(row["mobile_number"]) else encrypt_pii_field(row["mobile_number"])
                    if (
                        new_name != row["full_name"]
                        or new_email != row["email"]
                        or new_mobile != row["mobile_number"]
                        or row["email_hash"] != expected_hash
                    ):
                        conn.execute(
                            """
                            UPDATE customers
                            SET full_name = ?, email = ?, email_hash = ?, mobile_number = ?
                            WHERE cif_number = ?
                            """,
                            (new_name, new_email, expected_hash, new_mobile, row["cif_number"]),
                        )
                        counts["customers"] += 1
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_customers_email_hash ON customers(email_hash)")

            if "accounts" in tables:
                counts["accounts"] = _migrate_plain_columns(conn, "accounts", "account_id", ("account_number", "balance"))
            if "cards" in tables:
                counts["cards"] = _migrate_plain_columns(conn, "cards", "card_id", ("credit_limit",))
            if "transactions" in tables:
                counts["transactions"] = _migrate_plain_columns(conn, "transactions", "transaction_id", ("amount", "merchant"))
            if "chat_messages" in tables:
                counts["chat_messages"] = _migrate_plain_columns(conn, "chat_messages", "id", ("content", "metadata_json"))

            conn.commit()
            if sleep_until_ts is not None:
                remaining = sleep_until_ts - time.time() + 0.02
                if remaining > 0:
                    time.sleep(remaining)
            if any(counts.values()):
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            conn.rollback()
            raise
    return counts


def resolve_canonical_account_key(identifier: str, db_path: Path | None = None) -> str:
    """Map a submitted CIF or email to its canonical lowercase CIF when known, else normalized identifier."""
    cleaned = identifier.strip()
    if not cleaned:
        return ""
    email_idx = compute_email_blind_index(cleaned)
    try:
        with get_db_connection(db_path) as conn:
            row = conn.execute(
                "SELECT cif_number FROM customers WHERE UPPER(cif_number) = UPPER(?) OR email_hash = ?",
                (cleaned, email_idx),
            ).fetchone()
        if row is not None:
            return str(row["cif_number"]).lower()
    except sqlite3.Error:
        pass
    return cleaned.lower()


def get_last_chat_message_id(
    cif_number: str,
    session_id: str,
    db_path: Path | None = None,
) -> int:
    """Return the latest message row ID for a CIF and session (or 0 when empty)."""
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM chat_messages WHERE cif_number = ? AND session_id = ?",
            (cif_number, session_id),
        ).fetchone()
        return int(row[0]) if row else 0


def delete_chat_messages_after(
    cif_number: str,
    session_id: str,
    after_id: int,
    db_path: Path | None = None,
) -> int:
    """Delete persisted messages for a CIF and session after a checkpoint ID (used for demo retry rollback)."""
    with get_db_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM chat_messages WHERE cif_number = ? AND session_id = ? AND id > ?",
            (cif_number, session_id, after_id),
        )
        conn.commit()
        return int(cur.rowcount or 0)
