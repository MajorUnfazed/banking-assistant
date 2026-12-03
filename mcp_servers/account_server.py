"""Hardened Read-Only FastMCP 4 Customer Account Server with Server-Side JWT Authorization."""

import os
import re
import sqlite3
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import jwt
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from shared.config import settings
from shared.security import (
    correlation_id_var,
    decrypt_pii_field,
    get_logger,
    log_mcp_audit_event,
    mask_account_number,
    verify_mcp_token,
)

logger = get_logger("account_mcp")

UNIFORM_ACCESS_ERROR = "ACCESS_DENIED_OR_NOT_FOUND"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

mcp = FastMCP(
    name="account-mcp-server",
    instructions=(
        "Read-only customer account MCP server. Customer identity (CIF) is exclusively "
        "verified server-side from out-of-band meta['auth_token'] JWT and is NEVER accepted "
        "as a tool argument. Enforces strict cross-customer isolation and read-only SQLite access."
    ),
    mask_error_details=True,
    strict_input_validation=True,
)


class AccountBalanceItem(BaseModel):
    account_id: str = Field(description="Internal sandbox account identifier (e.g. ACC-A1).")
    masked_account_number: str = Field(description="Masked account number (ACCT-****-XXXX).")
    account_type: str = Field(description="Account type (SAVINGS, CURRENT, NRE_SAVINGS, FIXED_DEPOSIT).")
    currency: str = Field(description="3-letter ISO-4217 account currency code.")
    balance: str = Field(description="Decimal balance formatted to 2 decimal places.")
    status: str = Field(description="Account status (ACTIVE or FROZEN).")


class AccountBalanceOutput(BaseModel):
    accounts: list[AccountBalanceItem] = Field(description="Authenticated customer's non-closed accounts.")
    as_of: str = Field(description="UTC ISO-8601 ledger query timestamp.")
    source: str = Field(description="Read-only ledger data source label.")


class TransactionItem(BaseModel):
    transaction_id: str = Field(description="Unique transaction identifier (e.g. TXN-9001).")
    account_id: str = Field(description="Owning account identifier.")
    masked_account_number: str = Field(description="Masked owning account number.")
    amount: str = Field(description="Transaction amount formatted to 2 decimal places.")
    currency: str = Field(description="3-letter ISO-4217 transaction currency.")
    tx_type: str = Field(description="Transaction direction (DEBIT or CREDIT).")
    category: str = Field(description="Merchant/ledger category.")
    merchant: str = Field(description="Merchant or counterparty name.")
    status: str = Field(description="Settlement status (COMPLETED, PENDING, or FAILED).")
    created_at: str = Field(description="UTC ISO-8601 transaction timestamp.")


class RecentTransactionsOutput(BaseModel):
    transactions: list[TransactionItem] = Field(description="Page of matching transactions sorted newest-first.")
    count: int = Field(description="Number of transactions returned in this page.")
    total_matching: int = Field(description="Total matching transactions across all pages.")
    offset: int = Field(description="Pagination offset applied.")
    limit: int = Field(description="Maximum page size applied.")
    as_of: str = Field(description="UTC ISO-8601 ledger query timestamp.")


class CustomerCardItem(BaseModel):
    card_id: str = Field(description="Internal sandbox card identifier.")
    card_type: str = Field(description="Card product type (DEBIT or CREDIT).")
    card_tier: str = Field(description="Card tier label (e.g. Classic, Gold, Platinum, Premier Rewards).")
    card_last4: str = Field(description="Last 4 digits of card number.")
    masked_card_number: str = Field(description="PCI-masked card number (****-****-****-XXXX).")
    credit_limit: str | None = Field(description="Credit limit for CREDIT cards, or null for DEBIT cards.")
    status: str = Field(description="Card status (ACTIVE, FROZEN, BLOCKED, or CLOSED).")


class CustomerCardsOutput(BaseModel):
    cards: list[CustomerCardItem] = Field(description="Authenticated customer's masked card summaries.")
    count: int = Field(description="Total number of cards returned.")
    as_of: str = Field(description="UTC ISO-8601 ledger query timestamp.")


def _get_db_path() -> Path:
    raw = os.environ.get("DATABASE_PATH", settings.database_path)
    return settings.resolve_path(raw)


def _connect_readonly() -> sqlite3.Connection:
    """Open SQLite strictly in read-only URI mode with `PRAGMA query_only = ON`."""
    db_path = _get_db_path()
    if not db_path.exists():
        raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.")
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn
    except sqlite3.Error as exc:
        logger.error("Account MCP failed to open read-only SQLite DB: %s", exc)
        raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.") from exc


def _require_verified_cif(ctx: Context | None, tool_name: str) -> tuple[str, str]:
    """Independently verify HS256 MCP JWT (signature, audience, required claims, revocation) inside MCP server."""
    meta = ctx.request_context.meta if ctx is not None and ctx.request_context is not None else None
    trace_id = str(meta.get("trace_id", "-")) if isinstance(meta, dict) else "-"
    if not isinstance(meta, dict):
        log_mcp_audit_event(
            server="account",
            tool_name=tool_name,
            trace_id=trace_id,
            cif_number=None,
            status="denied",
            latency_ms=0.0,
            error_code="UNAUTHORIZED",
            metadata={"reason": "missing_meta"},
        )
        raise ToolError("UNAUTHORIZED: Missing authentication context.")

    auth_token = meta.get("auth_token")
    if not auth_token or not isinstance(auth_token, str):
        log_mcp_audit_event(
            server="account",
            tool_name=tool_name,
            trace_id=trace_id,
            cif_number=None,
            status="denied",
            latency_ms=0.0,
            error_code="UNAUTHORIZED",
            metadata={"reason": "missing_auth_token"},
        )
        raise ToolError("UNAUTHORIZED: Missing auth_token in request metadata.")

    if not _get_db_path().exists():
        log_mcp_audit_event(
            server="account",
            tool_name=tool_name,
            trace_id=trace_id,
            cif_number=None,
            status="error",
            latency_ms=0.0,
            error_code="ACCOUNT_SERVICE_UNAVAILABLE",
            metadata={"reason": "database_missing"},
        )
        raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.")

    try:
        verified_cif, jwt_trace_id = verify_mcp_token(auth_token, db_path=_get_db_path())
    except jwt.ExpiredSignatureError as exc:
        log_mcp_audit_event(
            server="account",
            tool_name=tool_name,
            trace_id=trace_id,
            cif_number=None,
            status="denied",
            latency_ms=0.0,
            error_code="UNAUTHORIZED",
            metadata={"reason": "expired_token"},
        )
        raise ToolError("UNAUTHORIZED: Authentication token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        log_mcp_audit_event(
            server="account",
            tool_name=tool_name,
            trace_id=trace_id,
            cif_number=None,
            status="denied",
            latency_ms=0.0,
            error_code="UNAUTHORIZED",
            metadata={"reason": "invalid_or_revoked_token"},
        )
        raise ToolError("UNAUTHORIZED: Invalid or revoked authentication token.") from exc

    return verified_cif, trace_id if trace_id != "-" else jwt_trace_id


def _fmt_decimal(raw: str) -> str:
    return f"{Decimal(decrypt_pii_field(raw)):.2f}"


def _row_to_transaction_item(
    row: sqlite3.Row,
    *,
    decrypted_merchant: str | None = None,
) -> TransactionItem:
    return TransactionItem(
        transaction_id=row["transaction_id"],
        account_id=row["account_id"],
        masked_account_number=mask_account_number(decrypt_pii_field(row["account_number"])),
        amount=_fmt_decimal(row["amount"]),
        currency=row["currency"],
        tx_type=row["tx_type"],
        category=row["category"],
        merchant=decrypted_merchant if decrypted_merchant is not None else decrypt_pii_field(row["merchant"]),
        status=row["status"],
        created_at=row["created_at"],
    )


def _validate_iso_date(raw: str | None, field_name: str) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if not _ISO_DATE_RE.match(cleaned):
        raise ToolError(f"INVALID_PARAMS: {field_name} must be formatted as YYYY-MM-DD.")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ToolError(f"INVALID_PARAMS: {field_name} is not a valid calendar date.") from exc
    return cleaned


@mcp.tool
def get_account_balance(
    ctx: Context,
    account_id: Annotated[
        str | None,
        Field(
            default=None,
            max_length=32,
            description="Optional account ID owned by the authenticated customer (e.g., ACC-A1). Omit to list all accounts.",
        ),
    ] = None,
) -> AccountBalanceOutput:
    """Return masked account balances (ACTIVE and FROZEN) strictly scoped to the verified customer CIF."""
    started = time.perf_counter()
    verified_cif, trace_id = _require_verified_cif(ctx, "get_account_balance")
    token = correlation_id_var.set(trace_id)
    try:
        conn = _connect_readonly()
        try:
            if account_id is not None:
                cleaned_id = account_id.strip().upper()
                if not cleaned_id:
                    raise ToolError("INVALID_PARAMS: account_id cannot be empty.")
                rows = conn.execute(
                    """
                    SELECT account_id, account_number, account_type, currency, balance, status
                    FROM accounts
                    WHERE cif_number = ? AND account_id = ? AND status != 'CLOSED'
                    """,
                    (verified_cif, cleaned_id),
                ).fetchall()
                if not rows:
                    log_mcp_audit_event(
                        server="account",
                        tool_name="get_account_balance",
                        trace_id=trace_id,
                        cif_number=verified_cif,
                        status="denied",
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error_code=UNIFORM_ACCESS_ERROR,
                        metadata={"requested_account_id": cleaned_id},
                    )
                    raise ToolError(UNIFORM_ACCESS_ERROR)
            else:
                rows = conn.execute(
                    """
                    SELECT account_id, account_number, account_type, currency, balance, status
                    FROM accounts
                    WHERE cif_number = ? AND status != 'CLOSED'
                    ORDER BY account_id ASC
                    """,
                    (verified_cif,),
                ).fetchall()
        except sqlite3.Error as exc:
            logger.error("SQLite failure in get_account_balance: %s", exc)
            raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.") from exc
        finally:
            conn.close()

        accounts = [
            AccountBalanceItem(
                account_id=row["account_id"],
                masked_account_number=mask_account_number(decrypt_pii_field(row["account_number"])),
                account_type=row["account_type"],
                currency=row["currency"],
                balance=_fmt_decimal(row["balance"]),
                status=row["status"],
            )
            for row in rows
        ]
        log_mcp_audit_event(
            server="account",
            tool_name="get_account_balance",
            trace_id=trace_id,
            cif_number=verified_cif,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            metadata={"account_count": len(accounts)},
        )
        return AccountBalanceOutput(
            accounts=accounts,
            as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            source="Horizon Sandbox Core Ledger (Read-Only)",
        )
    except ToolError as exc:
        if not str(exc).startswith(UNIFORM_ACCESS_ERROR):
            log_mcp_audit_event(
                server="account",
                tool_name="get_account_balance",
                trace_id=trace_id,
                cif_number=verified_cif,
                status="error",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_code=str(exc).split(":", 1)[0].strip(),
                metadata={"account_id": str(account_id) if account_id is not None else None},
            )
        raise
    finally:
        correlation_id_var.reset(token)


@mcp.tool
def get_recent_transactions(
    ctx: Context,
    account_id: Annotated[
        str | None,
        Field(default=None, max_length=32, description="Optional account ID owned by the authenticated customer."),
    ] = None,
    limit: Annotated[
        int,
        Field(default=10, ge=1, le=50, description="Maximum number of transactions to return (integer between 1 and 50)."),
    ] = 10,
    offset: Annotated[
        int,
        Field(default=0, ge=0, le=500, description="Pagination offset (integer between 0 and 500)."),
    ] = 0,
    start_date: Annotated[
        str | None,
        Field(default=None, description="Optional inclusive start date filter (YYYY-MM-DD)."),
    ] = None,
    end_date: Annotated[
        str | None,
        Field(default=None, description="Optional inclusive end date filter (YYYY-MM-DD)."),
    ] = None,
    tx_type: Annotated[
        Literal["DEBIT", "CREDIT"] | None,
        Field(default=None, description="Optional transaction direction filter: DEBIT or CREDIT."),
    ] = None,
    status: Annotated[
        Literal["COMPLETED", "PENDING", "FAILED"] | None,
        Field(default=None, description="Optional transaction status filter: COMPLETED, PENDING, or FAILED."),
    ] = None,
    merchant_query: Annotated[
        str | None,
        Field(default=None, max_length=100, description="Optional case-insensitive substring match against merchant name."),
    ] = None,
) -> RecentTransactionsOutput:
    """Return filtered, paginated recent transactions strictly scoped to the verified customer CIF."""
    started = time.perf_counter()
    verified_cif, trace_id = _require_verified_cif(ctx, "get_recent_transactions")
    token = correlation_id_var.set(trace_id)
    try:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 50:
            raise ToolError("INVALID_PARAMS: limit must be an integer between 1 and 50.")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or offset > 500:
            raise ToolError("INVALID_PARAMS: offset must be an integer between 0 and 500.")

        clean_start = _validate_iso_date(start_date, "start_date")
        clean_end = _validate_iso_date(end_date, "end_date")
        if clean_start and clean_end and clean_start > clean_end:
            raise ToolError("INVALID_PARAMS: start_date cannot be after end_date.")

        conn = _connect_readonly()
        try:
            where_clauses = ["t.cif_number = ?", "a.cif_number = ?"]
            params: list[object] = [verified_cif, verified_cif]

            if account_id is not None:
                cleaned_id = account_id.strip().upper()
                if not cleaned_id:
                    raise ToolError("INVALID_PARAMS: account_id cannot be empty.")
                owned = conn.execute(
                    "SELECT 1 FROM accounts WHERE cif_number = ? AND account_id = ?",
                    (verified_cif, cleaned_id),
                ).fetchone()
                if owned is None:
                    log_mcp_audit_event(
                        server="account",
                        tool_name="get_recent_transactions",
                        trace_id=trace_id,
                        cif_number=verified_cif,
                        status="denied",
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error_code=UNIFORM_ACCESS_ERROR,
                        metadata={"requested_account_id": cleaned_id},
                    )
                    raise ToolError(UNIFORM_ACCESS_ERROR)
                where_clauses.append("t.account_id = ?")
                params.append(cleaned_id)

            if clean_start:
                where_clauses.append("substr(t.created_at, 1, 10) >= ?")
                params.append(clean_start)
            if clean_end:
                where_clauses.append("substr(t.created_at, 1, 10) <= ?")
                params.append(clean_end)
            if tx_type:
                where_clauses.append("t.tx_type = ?")
                params.append(tx_type)
            if status:
                where_clauses.append("t.status = ?")
                params.append(status)

            where_sql = " AND ".join(where_clauses)
            merchant_needle = merchant_query.strip().lower() if merchant_query and merchant_query.strip() else ""

            if merchant_needle:
                # Merchants are Fernet-encrypted at rest, so filter in Python after decryption.
                candidate_rows = conn.execute(
                    f"""
                    SELECT t.transaction_id, t.account_id, a.account_number, t.amount,
                           t.currency, t.tx_type, t.category, t.merchant, t.status, t.created_at
                    FROM transactions t
                    JOIN accounts a ON a.account_id = t.account_id
                    WHERE {where_sql}
                    ORDER BY t.created_at DESC, t.transaction_id DESC
                    """,
                    params,
                ).fetchall()
                matched_pairs: list[tuple[sqlite3.Row, str]] = []
                for row in candidate_rows:
                    dec_merchant = decrypt_pii_field(row["merchant"])
                    if merchant_needle in dec_merchant.lower():
                        matched_pairs.append((row, dec_merchant))
                total_matching = len(matched_pairs)
                page_pairs = matched_pairs[offset : offset + limit]
                txns = [
                    _row_to_transaction_item(row, decrypted_merchant=dec_merchant)
                    for row, dec_merchant in page_pairs
                ]
            else:
                count_row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM transactions t
                    JOIN accounts a ON a.account_id = t.account_id
                    WHERE {where_sql}
                    """,
                    params,
                ).fetchone()
                total_matching = int(count_row["cnt"]) if count_row is not None else 0

                rows = conn.execute(
                    f"""
                    SELECT t.transaction_id, t.account_id, a.account_number, t.amount,
                           t.currency, t.tx_type, t.category, t.merchant, t.status, t.created_at
                    FROM transactions t
                    JOIN accounts a ON a.account_id = t.account_id
                    WHERE {where_sql}
                    ORDER BY t.created_at DESC, t.transaction_id DESC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, limit, offset],
                ).fetchall()
                txns = [_row_to_transaction_item(row) for row in rows]
        except sqlite3.Error as exc:
            logger.error("SQLite failure in get_recent_transactions: %s", exc)
            raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.") from exc
        finally:
            conn.close()
        log_mcp_audit_event(
            server="account",
            tool_name="get_recent_transactions",
            trace_id=trace_id,
            cif_number=verified_cif,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            metadata={"returned": len(txns), "total_matching": total_matching},
        )
        return RecentTransactionsOutput(
            transactions=txns,
            count=len(txns),
            total_matching=total_matching,
            offset=offset,
            limit=limit,
            as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    except ToolError as exc:
        if not str(exc).startswith(UNIFORM_ACCESS_ERROR):
            log_mcp_audit_event(
                server="account",
                tool_name="get_recent_transactions",
                trace_id=trace_id,
                cif_number=verified_cif,
                status="error",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_code=str(exc).split(":", 1)[0].strip(),
                metadata={"limit": limit, "offset": offset},
            )
        raise
    finally:
        correlation_id_var.reset(token)


@mcp.tool
def check_transaction_status(
    ctx: Context,
    transaction_id: Annotated[
        str,
        Field(max_length=32, description="Transaction ID owned by the authenticated customer (e.g., TXN-9001)."),
    ],
) -> TransactionItem:
    """Return status and details for a specific transaction owned by the verified customer CIF."""
    started = time.perf_counter()
    verified_cif, trace_id = _require_verified_cif(ctx, "check_transaction_status")
    token = correlation_id_var.set(trace_id)
    try:
        cleaned_id = transaction_id.strip().upper() if isinstance(transaction_id, str) else ""
        if not cleaned_id:
            raise ToolError("INVALID_PARAMS: transaction_id is required.")

        conn = _connect_readonly()
        try:
            row = conn.execute(
                """
                SELECT t.transaction_id, t.account_id, a.account_number, t.amount,
                       t.currency, t.tx_type, t.category, t.merchant, t.status, t.created_at
                FROM transactions t
                JOIN accounts a ON a.account_id = t.account_id
                WHERE t.cif_number = ? AND a.cif_number = ? AND t.transaction_id = ?
                """,
                (verified_cif, verified_cif, cleaned_id),
            ).fetchone()
        except sqlite3.Error as exc:
            logger.error("SQLite failure in check_transaction_status: %s", exc)
            raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.") from exc
        finally:
            conn.close()

        if row is None:
            log_mcp_audit_event(
                server="account",
                tool_name="check_transaction_status",
                trace_id=trace_id,
                cif_number=verified_cif,
                status="denied",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_code=UNIFORM_ACCESS_ERROR,
                metadata={"requested_transaction_id": cleaned_id},
            )
            raise ToolError(UNIFORM_ACCESS_ERROR)

        log_mcp_audit_event(
            server="account",
            tool_name="check_transaction_status",
            trace_id=trace_id,
            cif_number=verified_cif,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            metadata={"transaction_id": cleaned_id, "tx_status": row["status"]},
        )
        return _row_to_transaction_item(row)
    except ToolError as exc:
        if not str(exc).startswith(UNIFORM_ACCESS_ERROR):
            log_mcp_audit_event(
                server="account",
                tool_name="check_transaction_status",
                trace_id=trace_id,
                cif_number=verified_cif,
                status="error",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_code=str(exc).split(":", 1)[0].strip(),
                metadata={"transaction_id": str(transaction_id)},
            )
        raise
    finally:
        correlation_id_var.reset(token)


@mcp.tool
def get_customer_cards(
    ctx: Context,
    card_type: Annotated[
        Literal["DEBIT", "CREDIT"] | None,
        Field(default=None, description="Optional card type filter: DEBIT or CREDIT."),
    ] = None,
) -> CustomerCardsOutput:
    """Return masked debit/credit card summaries (never plaintext PANs) strictly for the verified customer CIF."""
    started = time.perf_counter()
    verified_cif, trace_id = _require_verified_cif(ctx, "get_customer_cards")
    token = correlation_id_var.set(trace_id)
    try:
        conn = _connect_readonly()
        try:
            if card_type is not None:
                rows = conn.execute(
                    """
                    SELECT card_id, card_type, card_tier, card_last4, credit_limit, status
                    FROM cards
                    WHERE cif_number = ? AND card_type = ?
                    ORDER BY card_id ASC
                    """,
                    (verified_cif, card_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT card_id, card_type, card_tier, card_last4, credit_limit, status
                    FROM cards
                    WHERE cif_number = ?
                    ORDER BY card_id ASC
                    """,
                    (verified_cif,),
                ).fetchall()
        except sqlite3.Error as exc:
            logger.error("SQLite failure in get_customer_cards: %s", exc)
            raise ToolError("ACCOUNT_SERVICE_UNAVAILABLE: Account data service temporarily unavailable.") from exc
        finally:
            conn.close()

        cards = [
            CustomerCardItem(
                card_id=row["card_id"],
                card_type=row["card_type"],
                card_tier=row["card_tier"],
                card_last4=row["card_last4"],
                masked_card_number=f"****-****-****-{row['card_last4']}",
                credit_limit=_fmt_decimal(row["credit_limit"]) if row["credit_limit"] is not None else None,
                status=row["status"],
            )
            for row in rows
        ]
        log_mcp_audit_event(
            server="account",
            tool_name="get_customer_cards",
            trace_id=trace_id,
            cif_number=verified_cif,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            metadata={"card_count": len(cards)},
        )
        return CustomerCardsOutput(
            cards=cards,
            count=len(cards),
            as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    except ToolError as exc:
        if not str(exc).startswith(UNIFORM_ACCESS_ERROR):
            log_mcp_audit_event(
                server="account",
                tool_name="get_customer_cards",
                trace_id=trace_id,
                cif_number=verified_cif,
                status="error",
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error_code=str(exc).split(":", 1)[0].strip(),
                metadata={"card_type": str(card_type) if card_type is not None else None},
            )
        raise
    finally:
        correlation_id_var.reset(token)


if __name__ == "__main__":
    mcp.run(transport="stdio", show_banner=False)
