"""Cryptographic security, JWT auth, cross-process revocation, PII masking, and structured logging."""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import jwt
from cryptography.fernet import Fernet

from shared.config import settings

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

PBKDF2_ITERATIONS: int = 600_000
LEGACY_PBKDF2_ITERATIONS: int = 100_000
_DUMMY_SALT: str = "00112233445566778899aabbccddeeff"

_fernet: Fernet | None = None
_fernet_cache_key: str | None = None
_fernet_lock = threading.Lock()

_revoked_tokens: dict[str, float] = {}
_revocation_lock = threading.Lock()
_mcp_audit_lock = threading.Lock()

# Canonical ordered masking patterns shared by logging, audit, and guardrails
CARD_PATTERN = re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}(\d{4})(?!\d|\.\d)")
ACCT_PATTERN = re.compile(r"\bACCT-\d{4}-(\d{4})\b")
SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-(\d{4})\b")
AADHAAR_PATTERN = re.compile(r"(?<![\d-])\b\d{4}[-\s]\d{4}[-\s](\d{4})\b(?![-\s]\d)")
IN_PAN_PATTERN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
US_PHONE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:\+?\d{1,3}[-\s])?(?:\(\d{3}\)|\d{3})[-\s]\d{3}[-\s](\d{4})(?![A-Za-z0-9_]|\.\d)"
)
MOBILE_OR_RAW_ACCT_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:\+?\d{1,3}[-\s])?\d{6,10}(\d{4})(?![A-Za-z0-9_]|\.\d|\s+(?:USD|EUR|GBP|INR|JPY|CAD|AUD|SGD|CHF|AED)\b)"
)
EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"
)
_PII_ENC_PREFIX = "enc:v1:"
_PROTECTED_JSON_ID_PATTERN = re.compile(
    r'("(?:correlation_id|session_id|trace_id|jti|original_amount|converted_amount|balance|amount|credit_limit|rate)"\s*:\s*")([^"]+)(")'
)

_SAFE_NUMERIC_OR_ID_KEYS = frozenset(
    {
        "correlation_id",
        "session_id",
        "trace_id",
        "jti",
        "original_amount",
        "converted_amount",
        "balance",
        "amount",
        "credit_limit",
        "rate",
    }
)
_SECRET_KEY_FRAGMENTS = ("password", "secret", "auth_token", "api_key", "encrypted_card")


def _get_fernet() -> Fernet:
    """Lazily initialize and cache the Fernet cipher for card PAN encryption."""
    global _fernet, _fernet_cache_key
    with _fernet_lock:
        if _fernet is None or settings.card_encryption_key != _fernet_cache_key:
            _fernet = Fernet(settings.card_encryption_key.encode("utf-8"))
            _fernet_cache_key = settings.card_encryption_key
        return _fernet


class RevocationPersistenceError(RuntimeError):
    """Raised when durable token revocation cannot be written to SQLite."""


def encrypt_card_number(card_number: str) -> str:
    """Encrypt a plaintext card PAN using Fernet (AES-128-CBC + HMAC-SHA256)."""
    return _get_fernet().encrypt(card_number.encode("utf-8")).decode("utf-8")


def decrypt_card_number(token: str) -> str:
    """Decrypt a Fernet-encrypted card PAN ciphertext."""
    return _get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")


def encrypt_pii_field(plaintext: str) -> str:
    """Encrypt a sensitive PII database column value using Fernet with version prefix."""
    token = _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return f"{_PII_ENC_PREFIX}{token}"


def decrypt_pii_field(value: str) -> str:
    """Decrypt an `enc:v1:` PII column value; pass through legacy unencrypted strings unchanged."""
    if not isinstance(value, str) or not value.startswith(_PII_ENC_PREFIX):
        return value
    raw_token = value[len(_PII_ENC_PREFIX):].encode("utf-8")
    return _get_fernet().decrypt(raw_token).decode("utf-8")


def compute_email_blind_index(email: str) -> str:
    """Compute a deterministic HMAC-SHA256 blind index for case-insensitive email lookup."""
    key = settings.get_fernet_key().encode("utf-8")
    normalized = email.strip().lower().encode("utf-8")
    return hmac.new(key, normalized, hashlib.sha256).hexdigest()


def mask_account_number(account_number: str) -> str:
    """Mask an account number to `ACCT-****-XXXX`."""
    if ACCT_PATTERN.search(account_number):
        return ACCT_PATTERN.sub(r"ACCT-****-\1", account_number)
    digits = re.sub(r"\D", "", account_number)
    if len(digits) >= 4:
        return f"ACCT-****-{digits[-4:]}"
    return "ACCT-****-****"


def mask_mobile(mobile: str) -> str:
    """Mask a mobile number leaving only the last 4 digits visible."""
    digits = re.sub(r"\D", "", mobile)
    if len(digits) >= 4:
        return f"******{digits[-4:]}"
    return "**********"


def mask_sensitive_text(text: str) -> str:
    """Mask sensitive PII/PCI patterns without corrupting trace IDs or monetary FX outputs."""
    if not text:
        return text

    placeholders: list[str] = []

    def _stash_protected(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"__PROTECTED_FIELD_{idx}__"

    working = _PROTECTED_JSON_ID_PATTERN.sub(_stash_protected, text)
    masked = EMAIL_PATTERN.sub("[REDACTED_EMAIL]", working)
    masked = CARD_PATTERN.sub(r"****-****-****-\1", masked)
    masked = ACCT_PATTERN.sub(r"ACCT-****-\1", masked)
    masked = SSN_PATTERN.sub(r"***-**-\1", masked)
    masked = AADHAAR_PATTERN.sub(r"****-****-\1", masked)
    masked = IN_PAN_PATTERN.sub("[REDACTED_PAN]", masked)
    masked = US_PHONE_PATTERN.sub(r"******\1", masked)
    masked = MOBILE_OR_RAW_ACCT_PATTERN.sub(r"******\1", masked)

    for idx, original in enumerate(placeholders):
        masked = masked.replace(f"__PROTECTED_FIELD_{idx}__", original)
    return masked


def mask_payload(value: Any) -> Any:
    """Recursively mask sensitive fields and secrets across nested dicts/lists."""
    if isinstance(value, str):
        return mask_sensitive_text(value)
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if any(secret_key in key_lower for secret_key in _SECRET_KEY_FRAGMENTS):
                sanitized[k] = "[REDACTED_SECRET]"
            elif key_lower in _SAFE_NUMERIC_OR_ID_KEYS and isinstance(v, str):
                sanitized[k] = v
            else:
                sanitized[k] = mask_payload(v)
        return sanitized
    if isinstance(value, list):
        return [mask_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(mask_payload(item) for item in value)
    return value


class MaskingFilter(logging.Filter):
    """Logging filter that masks sensitive patterns and attaches correlation_id."""

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        record.msg = mask_sensitive_text(rendered)
        record.args = ()
        record.correlation_id = correlation_id_var.get("-")
        if record.exc_text:
            record.exc_text = mask_sensitive_text(record.exc_text)
        return True


def get_logger(name: str) -> logging.Logger:
    """Return a stderr logger configured with MaskingFilter and correlation IDs."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)s | %(name)s | cid=%(correlation_id)s | %(message)s"
            )
        )
        handler.addFilter(MaskingFilter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def hash_password(
    password: str,
    salt: str | None = None,
    iterations: int = PBKDF2_ITERATIONS,
) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256 (default 600,000 iterations)."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify password against versioned (600k) or legacy (100k) PBKDF2 hashes."""
    if not stored_hash or "$" not in stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
        try:
            iterations = int(parts[1])
        except ValueError:
            return False
        salt, expected = parts[2], parts[3]
        if iterations <= 0 or not salt or not expected:
            return False
    elif len(parts) == 2:
        iterations = LEGACY_PBKDF2_ITERATIONS
        salt, expected = parts[0], parts[1]
        if not salt or not expected:
            return False
    else:
        return False

    candidate = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return secrets.compare_digest(candidate, expected)


def dummy_password_verify() -> None:
    """Execute constant-time dummy PBKDF2 derivation to mitigate user enumeration timing."""
    hashlib.pbkdf2_hmac(
        "sha256",
        b"dummy-timing-equalization-password",
        _DUMMY_SALT.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _resolve_revocation_db(db_path: Path | None = None) -> Path:
    return db_path if db_path is not None else settings.get_database_path()


def _ensure_revoked_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS revoked_tokens (
            token_hash TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL,
            revoked_at TEXT NOT NULL
        )
        """
    )


def _prune_revoked_cache_locked(now_ts: float) -> None:
    """Evict expired entries from the in-memory revocation cache to bound memory usage."""
    expired = [fp for fp, exp_ts in _revoked_tokens.items() if exp_ts + 60.0 < now_ts]
    for fp in expired:
        _revoked_tokens.pop(fp, None)


def revoke_token(
    token: str,
    expires_at: str | None = None,
    db_path: Path | None = None,
    *,
    expires_at_ts: int | float | None = None,
) -> None:
    """Revoke a JWT both in-memory and durably in SQLite (fail-closed on persistence failure)."""
    fp = _token_fingerprint(token)
    now = datetime.now(UTC)
    exp_dt: datetime
    if expires_at_ts is not None:
        exp_dt = datetime.fromtimestamp(float(expires_at_ts), tz=UTC)
        expires_at = exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    elif expires_at is None:
        try:
            unverified = jwt.decode(token, options={"verify_signature": False})
            exp_val = unverified.get("exp")
            if isinstance(exp_val, (int, float)):
                exp_dt = datetime.fromtimestamp(float(exp_val), tz=UTC)
            else:
                exp_dt = now + timedelta(hours=2)
        except jwt.PyJWTError:
            exp_dt = now + timedelta(hours=2)
        expires_at = exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        try:
            exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            exp_dt = now + timedelta(hours=2)

    with _revocation_lock:
        _prune_revoked_cache_locked(now.timestamp())
        _revoked_tokens[fp] = exp_dt.timestamp()

    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    target_db = _resolve_revocation_db(db_path)
    if not target_db.parent.exists() or not target_db.exists():
        get_logger("horizon.security").error("Revocation store is unavailable at %s", target_db)
        raise RevocationPersistenceError("Revocation store is unavailable.")
    try:
        conn = sqlite3.connect(target_db, timeout=5.0)
        try:
            _ensure_revoked_table(conn)
            conn.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (now_iso,))
            conn.execute(
                """
                INSERT OR REPLACE INTO revoked_tokens (token_hash, expires_at, revoked_at)
                VALUES (?, ?, ?)
                """,
                (fp, expires_at, now_iso),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        get_logger("horizon.security").error("Failed to persist token revocation to SQLite: %s", exc)
        raise RevocationPersistenceError(f"Failed to persist token revocation: {exc}") from exc


def is_token_revoked(token: str, db_path: Path | None = None) -> bool:
    """Check both process-local cache and persisted SQLite revocation store (strict fail-closed)."""
    fp = _token_fingerprint(token)
    now_ts = datetime.now(UTC).timestamp()
    with _revocation_lock:
        _prune_revoked_cache_locked(now_ts)
        if fp in _revoked_tokens:
            return True

    target_db = _resolve_revocation_db(db_path)
    if not target_db.exists():
        get_logger("horizon.security").warning("Revocation DB does not exist at %s (fail-closed)", target_db)
        return True

    try:
        conn = sqlite3.connect(f"file:{target_db.as_posix()}?mode=ro", uri=True, timeout=5.0)
        try:
            row = conn.execute(
                "SELECT 1 FROM revoked_tokens WHERE token_hash = ? LIMIT 1",
                (fp,),
            ).fetchone()
            return row is not None
        except sqlite3.Error as exc:
            get_logger("horizon.security").warning("Revocation DB error (fail-closed): %s", exc)
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        get_logger("horizon.security").warning("Revocation DB connection failed (fail-closed): %s", exc)
        return True


def clear_revoked_tokens_cache() -> None:
    """Clear the process-local revoked token set (used by isolated test fixtures)."""
    with _revocation_lock:
        _revoked_tokens.clear()


def create_cif_token(cif_number: str, expires_minutes: int | None = None) -> str:
    """Mint a signed HS256 user session JWT bound to a verified CIF."""
    ttl = settings.jwt_expire_minutes if expires_minutes is None else expires_minutes
    now = datetime.now(UTC)
    payload = {
        "sub": cif_number,
        "typ": "session",
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(minutes=ttl),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def verify_cif_token(token: str, db_path: Path | None = None) -> str:
    """Verify a user session JWT including required claims, type, and persisted revocation."""
    if not token or is_token_revoked(token, db_path=db_path):
        raise jwt.InvalidTokenError("Token is missing or revoked")
    payload = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=["HS256"],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
    if payload.get("typ") != "session":
        raise jwt.InvalidTokenError("Invalid session token type")
    cif_number = payload.get("sub")
    if not cif_number or not isinstance(cif_number, str):
        raise jwt.InvalidTokenError("Token missing CIF subject")
    return cif_number


def create_mcp_token(cif_number: str, trace_id: str, expires_minutes: int | None = None) -> str:
    """Mint a short-lived, audience-scoped HS256 MCP access JWT using a dedicated signing key."""
    ttl = settings.mcp_jwt_expire_minutes if expires_minutes is None else expires_minutes
    now = datetime.now(UTC)
    payload = {
        "sub": cif_number,
        "aud": "account-mcp",
        "typ": "mcp_access",
        "trace_id": trace_id,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(minutes=ttl),
    }
    return jwt.encode(payload, settings.get_mcp_jwt_secret(), algorithm="HS256")


def verify_mcp_token(token: str, db_path: Path | None = None) -> tuple[str, str]:
    """Verify an Account MCP access JWT including dedicated key, audience, required claims, and revocation."""
    if not token or is_token_revoked(token, db_path=db_path):
        raise jwt.InvalidTokenError("Missing or revoked MCP auth token")
    payload = jwt.decode(
        token,
        settings.get_mcp_jwt_secret(),
        algorithms=["HS256"],
        audience="account-mcp",
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
    cif_number = payload.get("sub")
    if not cif_number or not isinstance(cif_number, str):
        raise jwt.InvalidTokenError("MCP token missing CIF subject")
    if payload.get("typ") != "mcp_access":
        raise jwt.InvalidTokenError("Invalid MCP token type")
    trace_id = str(payload.get("trace_id", "-"))
    return cif_number, trace_id


def log_mcp_audit_event(
    *,
    server: Literal["fx", "account"],
    tool_name: str,
    trace_id: str,
    cif_number: str | None,
    status: Literal["ok", "stale", "denied", "error"],
    latency_ms: float,
    error_code: str | None = None,
    metadata: dict[str, Any] | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Write a structured, PII-masked JSONL entry for an MCP server tool invocation."""
    override = os.environ.get("MCP_AUDIT_LOG_PATH")
    target = log_path if log_path is not None else settings.resolve_path(override or settings.mcp_audit_log_path)
    record: dict[str, Any] = {
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "server": server,
        "tool_name": tool_name,
        "trace_id": trace_id,
        "cif_number": cif_number or "ANONYMOUS",
        "status": status,
        "latency_ms": round(float(latency_ms), 2),
        "error_code": error_code,
        "metadata": mask_payload(metadata or {}),
    }
    serialized = mask_sensitive_text(json.dumps(record, ensure_ascii=False))
    with _mcp_audit_lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(serialized + "\n")
    return record
