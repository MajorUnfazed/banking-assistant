"""Security, encryption, masking, JWT hardening, revocation, and bootstrap keygen tests."""

import hashlib
import io
import json
import logging
import sqlite3
from pathlib import Path

import jwt
import pytest
from cryptography.fernet import Fernet

from backend.audit import log_audit_event
from backend.db import (
    authenticate_customer,
    ensure_db_schema_migrated,
    get_chat_history,
    get_customer_accounts,
    get_customer_cards,
)
from backend.guardrails import screen_input
from run_local import ensure_env
from shared.config import Settings, settings
from shared.security import (
    LEGACY_PBKDF2_ITERATIONS,
    MaskingFilter,
    RevocationPersistenceError,
    clear_revoked_tokens_cache,
    compute_email_blind_index,
    correlation_id_var,
    create_cif_token,
    create_mcp_token,
    decrypt_card_number,
    decrypt_pii_field,
    encrypt_card_number,
    encrypt_pii_field,
    hash_password,
    hash_token,
    is_token_revoked,
    log_mcp_audit_event,
    mask_cif_for_audit,
    mask_sensitive_text,
    revoke_token,
    verify_cif_token,
    verify_cif_token_with_exp,
    verify_mcp_token,
    verify_password,
)


def test_fernet_card_encryption_roundtrip_and_uniqueness() -> None:
    pan = "4000-0000-0000-4242"
    ct1 = encrypt_card_number(pan)
    ct2 = encrypt_card_number(pan)
    assert ct1 != pan
    assert ct1 != ct2
    assert ct1.startswith("gAAAA")
    assert decrypt_card_number(ct1) == pan
    assert decrypt_card_number(ct2) == pan


def test_seeded_sqlite_stores_only_encrypted_card_numbers() -> None:
    db_path = settings.get_database_path()
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT card_id, card_last4, encrypted_card_number FROM cards").fetchall()
    finally:
        conn.close()

    assert len(rows) == 8
    for _card_id, last4, enc in rows:
        assert enc.startswith("gAAAA")
        assert "4000-0000-0000" not in enc
        decrypted = decrypt_card_number(enc)
        assert decrypted.endswith(last4)


def test_mask_sensitive_text_masks_pii_without_corrupting_ids_or_fx_amounts() -> None:
    raw = (
        "Card 4000-0000-0000-4242 and 4532 1111 2222 9876 on ACCT-1001-8842 "
        "mobile +91-9845011223 US 555-234-5678 SSN 123-45-6789 "
        "Aadhaar 1234 5678 9012 PAN ABCDE1234F"
    )
    masked = mask_sensitive_text(raw)
    assert "4000-0000-0000-4242" not in masked
    assert "****-****-****-4242" in masked
    assert "****-****-****-9876" in masked
    assert "ACCT-1001-8842" not in masked
    assert "ACCT-****-8842" in masked
    assert "9845011223" not in masked
    assert "******1223" in masked
    assert "555-234-5678" not in masked
    assert "123-45-6789" not in masked
    assert "***-**-6789" in masked
    assert "1234 5678 9012" not in masked
    assert "****-****-9012" in masked
    assert "ABCDE1234F" not in masked
    assert "[REDACTED_PAN]" in masked

    # Regression: hex/prefixed trace IDs and decimal 10+ digit / currency-suffixed FX outputs must NEVER be corrupted!
    json_line = '{"correlation_id": "1234567890abcdef", "session_id": "sess-998877665575", "converted_amount": "1524000000.00"}'
    assert mask_sensitive_text(json_line) == json_line
    fx_text = "Converted 10000000.00 USD = 1524000000 JPY (or 1524000000.00 JPY)"
    assert mask_sensitive_text(fx_text) == fx_text

    # Regression: 16-digit card number must NOT double-trigger PII_AADHAAR or PII_MOBILE
    screened = screen_input("Check my card 4000-0000-0000-4242 please")
    assert screened.flags == ["PII_CARD_NUMBER"]


def test_masking_filter_redacts_log_stream_and_injects_correlation_id() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("cid=%(correlation_id)s | %(message)s"))
    handler.addFilter(MaskingFilter())

    test_logger = logging.getLogger("test_masking_logger")
    test_logger.handlers.clear()
    test_logger.addHandler(handler)
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False

    tok = correlation_id_var.set("corr-9988")
    try:
        test_logger.info("PAN=%s acct=%s phone=%s", "4000-0000-0000-8811", "ACCT-2002-4419", "+91-9845099887")
    finally:
        correlation_id_var.reset(tok)

    output = stream.getvalue()
    assert "cid=corr-9988" in output
    assert "4000-0000-0000-8811" not in output
    assert "****-****-****-8811" in output
    assert "ACCT-2002-4419" not in output
    assert "ACCT-****-4419" in output
    assert "9845099887" not in output


def test_password_hashing_600k_and_legacy_100k_compatibility() -> None:
    hashed = hash_password("SecureSandbox!2026")
    assert hashed.startswith("pbkdf2_sha256$600000$")
    assert verify_password("SecureSandbox!2026", hashed) is True
    assert verify_password("wrong-pass", hashed) is False

    # Explicitly exercise legacy 2-part 100k-iteration PBKDF2 hash format (`salt$digest`)
    legacy_salt = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    legacy_digest = hashlib.pbkdf2_hmac(
        "sha256",
        b"LegacyPass!2024",
        legacy_salt.encode("utf-8"),
        LEGACY_PBKDF2_ITERATIONS,
    ).hex()
    legacy_hash = f"{legacy_salt}${legacy_digest}"
    assert verify_password("LegacyPass!2024", legacy_hash) is True
    assert verify_password("wrong-legacy", legacy_hash) is False

    assert verify_password("any", "malformed_hash_without_separator") is False
    assert verify_password("any", "") is False


def test_revocation_check_fails_closed_on_corrupt_sqlite_database(tmp_path: Path) -> None:
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 16)
    token = create_cif_token("CIF10001")
    clear_revoked_tokens_cache()
    assert is_token_revoked(token, db_path=corrupt_db) is True


def test_session_jwt_verification_expiry_tampering_missing_exp_and_persisted_revocation() -> None:
    valid = create_cif_token("CIF10001", expires_minutes=15)
    assert verify_cif_token(valid) == "CIF10001"

    expired = create_cif_token("CIF10001", expires_minutes=-1)
    with pytest.raises(jwt.ExpiredSignatureError):
        verify_cif_token(expired)

    tampered = valid[:-4] + ("AAAA" if not valid.endswith("AAAA") else "BBBB")
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(tampered)

    # Token missing `exp` claim must be rejected (`options={"require": ["exp", ...]}`)
    no_exp = jwt.encode(
        {"sub": "CIF10001", "typ": "session", "jti": "abc", "iat": 1700000000},
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(no_exp)

    # Persisted revocation survives in-memory cache clear (simulating server restart / other worker)
    revoke_token(valid)
    clear_revoked_tokens_cache()
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(valid)


def test_mcp_jwt_split_secret_audience_expiry_and_tampering() -> None:
    assert settings.get_mcp_jwt_secret() != settings.jwt_secret
    session_jwt = create_cif_token("CIF10002")
    _, parent_exp = verify_cif_token_with_exp(session_jwt)
    parent_hash = hash_token(session_jwt)

    token = create_mcp_token(
        "CIF10002",
        trace_id="trace-abc",
        expires_minutes=2,
        parent_token_hash=parent_hash,
        parent_exp=parent_exp,
    )
    cif, trace_id = verify_mcp_token(token)
    assert cif == "CIF10002"
    assert trace_id == "trace-abc"

    with pytest.raises(jwt.InvalidTokenError):
        verify_mcp_token(session_jwt)

    expired_mcp = create_mcp_token(
        "CIF10002",
        trace_id="trace-exp",
        expires_minutes=-1,
        parent_token_hash=parent_hash,
        parent_exp=parent_exp,
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        verify_mcp_token(expired_mcp)

    wrong_secret = jwt.encode(
        {"sub": "CIF10002", "aud": "account-mcp", "typ": "mcp_access"},
        "wrong-secret-key-not-matching-server-secret",
        algorithm="HS256",
    )
    with pytest.raises(jwt.InvalidTokenError):
        verify_mcp_token(wrong_secret)

    # Explicitly setting MCP_JWT_SECRET == JWT_SECRET must be rejected by Settings validator
    from cryptography.fernet import Fernet
    from pydantic import ValidationError

    from shared.config import Settings

    same_secret = "b" * 48
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            jwt_secret=same_secret,
            mcp_jwt_secret=same_secret,
            card_encryption_key=Fernet.generate_key().decode("ascii"),
        )


def test_audit_logger_writes_masked_jsonl_with_intact_correlation_id(tmp_path: Path) -> None:
    audit_file = tmp_path / "audit_test.jsonl"
    log_audit_event(
        correlation_id="corr-123456789012",
        cif_number="CIF10001",
        event_type="test_event",
        tools_called=["get_account_balance"],
        latency_ms=42.5,
        guardrail_flags=["PII_CARD_NUMBER"],
        payload={
            "message": "Card 4000-0000-0000-4242 on ACCT-1001-8842 phone +91-9845011223",
            "auth_token": "super-secret-jwt",
        },
        audit_path=audit_file,
    )
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["correlation_id"] == "corr-123456789012"
    assert parsed["cif_number"].startswith("CIF***01#")
    assert "CIF10001" not in lines[0]
    assert "4000-0000-0000-4242" not in lines[0]
    assert "ACCT-1001-8842" not in lines[0]
    assert "9845011223" not in lines[0]
    assert "super-secret-jwt" not in lines[0]
    assert parsed["payload"]["auth_token"] == "[REDACTED_SECRET]"


def test_settings_rejects_placeholder_secrets_and_ensure_env_generates_valid_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, jwt_secret="replace-with-random-hex-secret", card_encryption_key=Fernet.generate_key().decode())
    with pytest.raises(ValueError):
        Settings(_env_file=None, jwt_secret="a" * 64, card_encryption_key="replace-with-fernet-key")

    # Clear process env overrides so Settings genuinely validates the `.env` written by `ensure_env()`
    for env_key in ("JWT_SECRET", "MCP_JWT_SECRET", "ADMIN_API_KEY", "CARD_ENCRYPTION_KEY"):
        monkeypatch.delenv(env_key, raising=False)

    # Simulate fresh clone `.env.example` -> `ensure_env()` produces valid cryptographic keys incl. ADMIN_API_KEY
    (tmp_path / ".env.example").write_text(
        "JWT_SECRET=replace-with-random-hex-secret\n"
        "MCP_JWT_SECRET=\n"
        "ADMIN_API_KEY=\n"
        "CARD_ENCRYPTION_KEY=replace-with-fernet-key\n",
        encoding="utf-8",
    )
    generated_env = ensure_env(root_dir=tmp_path)
    loaded = Settings(_env_file=str(generated_env))
    assert len(loaded.jwt_secret) == 64
    assert loaded.mcp_jwt_secret is not None and len(loaded.mcp_jwt_secret) == 64
    assert loaded.admin_api_key is not None and len(loaded.admin_api_key) == 64
    assert loaded.jwt_secret != loaded.mcp_jwt_secret
    Fernet(loaded.card_encryption_key.encode("utf-8"))


def test_mask_sensitive_text_redacts_emails() -> None:
    raw = "Failed login for mentor@example.invalid and contact aarav@sandbox.bank immediately."
    masked = mask_sensitive_text(raw)
    assert "mentor@example.invalid" not in masked
    assert "aarav@sandbox.bank" not in masked
    assert masked.count("[REDACTED_EMAIL]") == 2


def test_pii_field_encryption_and_blind_index() -> None:
    email = "Aarav@Sandbox.Bank"
    ct1 = encrypt_pii_field(email)
    ct2 = encrypt_pii_field(email)
    assert ct1.startswith("enc:v1:")
    assert ct1 != ct2
    assert decrypt_pii_field(ct1) == email
    assert decrypt_pii_field(ct2) == email
    assert decrypt_pii_field("legacy-plaintext-value") == "legacy-plaintext-value"
    idx1 = compute_email_blind_index("  Aarav@Sandbox.Bank ")
    idx2 = compute_email_blind_index("aarav@sandbox.bank")
    assert idx1 == idx2 and len(idx1) == 64


def test_revocation_fail_closed_on_missing_db_and_missing_table(tmp_path: Path) -> None:
    token = create_cif_token("CIF10001")
    missing_db = tmp_path / "does_not_exist.db"
    clear_revoked_tokens_cache()
    assert is_token_revoked(token, db_path=missing_db) is True

    no_table_db = tmp_path / "no_revocation_table.db"
    conn = sqlite3.connect(no_table_db)
    conn.execute("CREATE TABLE dummy (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    clear_revoked_tokens_cache()
    assert is_token_revoked(token, db_path=no_table_db) is True

    clear_revoked_tokens_cache()
    with pytest.raises(RevocationPersistenceError):
        revoke_token(token, db_path=missing_db)
    assert is_token_revoked(token) is True


def test_seeded_db_contains_no_plaintext_pii() -> None:
    db_path = settings.get_database_path()
    raw_bytes = db_path.read_bytes()
    for sensitive in (
        b"Aarav Menon",
        b"Priya Nair",
        b"aarav@sandbox.bank",
        b"priya@sandbox.bank",
        b"9845011223",
        b"ACCT-1001-8842",
        b"4000-0000-0000-4242",
    ):
        assert sensitive not in raw_bytes

    conn = sqlite3.connect(db_path)
    try:
        cust_rows = conn.execute("SELECT full_name, email, email_hash, mobile_number FROM customers").fetchall()
        acct_rows = conn.execute("SELECT account_number FROM accounts").fetchall()
        card_rows = conn.execute("SELECT encrypted_card_number FROM cards").fetchall()
    finally:
        conn.close()

    assert len(cust_rows) == 6
    for full_name, email, email_hash, mobile in cust_rows:
        assert full_name.startswith("enc:v1:")
        assert email.startswith("enc:v1:")
        assert len(email_hash) == 64
        assert mobile.startswith("enc:v1:")
    assert len(acct_rows) == 8
    for (acct_num,) in acct_rows:
        assert acct_num.startswith("enc:v1:")
    assert len(card_rows) == 8
    for (enc_pan,) in card_rows:
        assert enc_pan.startswith("gAAAA")


def test_seeded_db_encrypts_all_financial_and_pii_columns() -> None:
    db_path = settings.get_database_path()
    raw_bytes = db_path.read_bytes()
    for sensitive in (
        b"5420.75",
        b"19850.40",
        b"Apex Airlines",
        b"Global Electronics",
        b"5000.00",
        b"15000.00",
    ):
        assert sensitive not in raw_bytes

    conn = sqlite3.connect(db_path)
    try:
        acct_rows = conn.execute("SELECT balance FROM accounts").fetchall()
        card_rows = conn.execute("SELECT credit_limit FROM cards").fetchall()
        tx_rows = conn.execute("SELECT amount, merchant FROM transactions").fetchall()
    finally:
        conn.close()

    assert len(acct_rows) == 8
    for (bal,) in acct_rows:
        assert str(bal).startswith("enc:v1:")
    assert any(lim is not None for (lim,) in card_rows)
    for (lim,) in card_rows:
        if lim is not None:
            assert str(lim).startswith("enc:v1:")
    assert len(tx_rows) >= 36
    for amt, merch in tx_rows:
        assert str(amt).startswith("enc:v1:")
        assert str(merch).startswith("enc:v1:")


def test_audit_cif_is_pseudonymized(tmp_path: Path) -> None:
    masked1 = mask_cif_for_audit("CIF10001")
    masked2 = mask_cif_for_audit("cif10001")
    assert masked1 == masked2
    assert masked1.startswith("CIF***01#")
    assert mask_cif_for_audit("ANONYMOUS") == "ANONYMOUS"
    assert mask_cif_for_audit(None) == "ANONYMOUS"

    api_log = tmp_path / "r9_audit.jsonl"
    mcp_log = tmp_path / "r9_mcp_audit.jsonl"
    log_audit_event(
        correlation_id="corr-r9-cif-1",
        cif_number="CIF10001",
        event_type="r9_check",
        tools_called=["get_account_balance"],
        latency_ms=10.0,
        guardrail_flags=[],
        payload={"note": "CIF10001 lookup"},
        audit_path=api_log,
    )
    log_mcp_audit_event(
        server="account",
        tool_name="get_account_balance",
        trace_id="corr-r9-cif-1",
        cif_number="CIF10001",
        status="ok",
        latency_ms=2.0,
        log_path=mcp_log,
    )
    api_raw = api_log.read_text(encoding="utf-8")
    mcp_raw = mcp_log.read_text(encoding="utf-8")
    assert "CIF10001" not in api_raw
    assert masked1 in api_raw
    assert "CIF10001" not in mcp_raw
    assert masked1 in mcp_raw


def test_delegated_mcp_token_invalidated_on_parent_session_logout() -> None:
    session_tok = create_cif_token("CIF10001", expires_minutes=1)
    session_claims = jwt.decode(session_tok, options={"verify_signature": False})
    parent_exp = int(session_claims["exp"])

    child_mcp = create_mcp_token(
        "CIF10001",
        trace_id="trace-r9-del",
        expires_minutes=15,
        parent_token_hash=hash_token(session_tok),
        parent_exp=parent_exp,
    )
    child_claims = jwt.decode(child_mcp, options={"verify_signature": False})
    assert int(child_claims["exp"]) <= parent_exp
    assert child_claims["pth"] == hash_token(session_tok)

    verified_cif, verified_trace = verify_mcp_token(child_mcp)
    assert verified_cif == "CIF10001"
    assert verified_trace == "trace-r9-del"

    revoke_token(session_tok)
    clear_revoked_tokens_cache()
    with pytest.raises(jwt.InvalidTokenError):
        verify_mcp_token(child_mcp)


def test_pii_masking_dot_cards_amex_lowercase_pan_and_account_context() -> None:
    cases = [
        ("Card dot 4000.0000.0000.4242 please.", "4000.0000.0000.4242", "PII_CARD_NUMBER"),
        ("Amex 3782-822463-10005 active?", "3782-822463-10005", "PII_CARD_NUMBER"),
        ("My lowercase PAN is abcde1234f.", "abcde1234f", "PII_INDIAN_PAN"),
        ("My account is 1234567890 USD right now.", "1234567890", "PII_ACCOUNT_NUMBER"),
        ("Check acct-1001-8842 details.", "acct-1001-8842", "PII_ACCOUNT_NUMBER"),
    ]
    for msg, raw_secret, expected_flag in cases:
        masked = mask_sensitive_text(msg)
        assert raw_secret not in masked
        scr = screen_input(msg)
        assert expected_flag in scr.flags
        assert raw_secret not in scr.sanitized_message

    safe = "Transfer 5000000 USD tomorrow."
    assert mask_sensitive_text(safe) == safe
    scr_safe = screen_input(safe)
    assert scr_safe.flags == []
    assert scr_safe.sanitized_message == safe


def test_legacy_db_schema_migration_upgrades_in_place(tmp_path: Path) -> None:
    legacy_db = tmp_path / "legacy_pre_r8.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE customers (
            cif_number TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL,
            mobile_number TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            segment TEXT NOT NULL
        );
        CREATE TABLE accounts (
            account_id TEXT PRIMARY KEY,
            cif_number TEXT NOT NULL,
            account_number TEXT NOT NULL UNIQUE,
            account_type TEXT NOT NULL,
            currency TEXT NOT NULL,
            balance TEXT NOT NULL,
            status TEXT NOT NULL
        );
        CREATE TABLE cards (
            card_id TEXT PRIMARY KEY,
            cif_number TEXT NOT NULL,
            card_type TEXT NOT NULL,
            card_tier TEXT NOT NULL,
            card_last4 TEXT NOT NULL,
            encrypted_card_number TEXT NOT NULL,
            credit_limit TEXT,
            status TEXT NOT NULL
        );
        CREATE TABLE transactions (
            transaction_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            cif_number TEXT NOT NULL,
            amount TEXT NOT NULL,
            currency TEXT NOT NULL,
            tx_type TEXT NOT NULL,
            category TEXT NOT NULL,
            merchant TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cif_number TEXT NOT NULL,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata_json TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
        ("CIF10001", "Aarav Menon", "aarav@sandbox.bank", "+91-9845011223", hash_password("demo123"), "Retail"),
    )
    conn.execute(
        "INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("ACC-A1", "CIF10001", "ACCT-1001-8842", "SAVINGS", "USD", "5420.75", "ACTIVE"),
    )
    conn.execute(
        "INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("CRD-101", "CIF10001", "CREDIT", "CASHBACK", "4242", encrypt_card_number("4000-0000-0000-4242"), "5000.00", "ACTIVE"),
    )
    conn.execute(
        "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("TXN-9002", "ACC-A1", "CIF10001", "-480.00", "USD", "DEBIT", "TRAVEL", "Apex Airlines", "PENDING", "2026-11-26T14:40:00Z"),
    )
    conn.execute(
        "INSERT INTO chat_messages (cif_number, session_id, role, content, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("CIF10001", "s-leg", "user", "legacy secret chat question", '{"topic":"legacy-secret-topic"}', "2026-11-26T14:40:00Z"),
    )
    conn.commit()
    conn.close()

    counts = ensure_db_schema_migrated(legacy_db)
    assert counts == {"customers": 1, "accounts": 1, "cards": 1, "transactions": 1, "chat_messages": 1}
    # Idempotent re-run performs zero additional updates
    counts_again = ensure_db_schema_migrated(legacy_db)
    assert counts_again == {"customers": 0, "accounts": 0, "cards": 0, "transactions": 0, "chat_messages": 0}

    authed = authenticate_customer("aarav@sandbox.bank", "demo123", db_path=legacy_db)
    assert authed is not None and authed["cif_number"] == "CIF10001"
    accts = get_customer_accounts("CIF10001", db_path=legacy_db)
    assert accts[0]["balance"] == "5420.75"
    cards = get_customer_cards("CIF10001", db_path=legacy_db)
    assert cards[0]["credit_limit"] == "5000.00"
    hist = get_chat_history("CIF10001", "s-leg", db_path=legacy_db)
    assert hist[0]["content"] == "legacy secret chat question"
    assert hist[0]["metadata"] == {"topic": "legacy-secret-topic"}

    raw_migrated = legacy_db.read_bytes()
    for plain in (
        b"Aarav Menon",
        b"aarav@sandbox.bank",
        b"ACCT-1001-8842",
        b"5420.75",
        b"5000.00",
        b"Apex Airlines",
        b"legacy secret chat question",
        b"legacy-secret-topic",
    ):
        assert plain not in raw_migrated


def test_ensure_env_replaces_placeholders_and_handles_missing_example(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for env_key in ("JWT_SECRET", "MCP_JWT_SECRET", "ADMIN_API_KEY", "CARD_ENCRYPTION_KEY"):
        monkeypatch.delenv(env_key, raising=False)

    # 1. Missing `.env` AND missing `.env.example` -> minimal valid template created
    no_ex_dir = tmp_path / "no_example"
    no_ex_dir.mkdir()
    gen_env = ensure_env(root_dir=no_ex_dir)
    loaded = Settings(_env_file=str(gen_env))
    assert len(loaded.jwt_secret) == 64
    Fernet(loaded.card_encryption_key.encode("utf-8"))

    # 2. Existing `.env` with placeholder secrets -> repairs placeholders while keeping real LLM_API_KEY
    pl_dir = tmp_path / "placeholder_env"
    pl_dir.mkdir()
    existing_env = pl_dir / ".env"
    existing_env.write_text(
        "JWT_SECRET=replace-with-random-hex-secret\n"
        "CARD_ENCRYPTION_KEY=replace-with-fernet-key\n"
        "LLM_API_KEY=real-user-api-key-123\n",
        encoding="utf-8",
    )
    repaired_env = ensure_env(root_dir=pl_dir)
    loaded_rep = Settings(_env_file=str(repaired_env))
    assert len(loaded_rep.jwt_secret) == 64
    Fernet(loaded_rep.card_encryption_key.encode("utf-8"))
    assert "LLM_API_KEY=real-user-api-key-123" in repaired_env.read_text(encoding="utf-8")


def test_d4_protected_json_keys_do_not_exempt_pii_values(tmp_path: Path) -> None:
    """Protected JSON/audit keys must only exempt valid numeric or safe-ID values, never raw PII."""
    # 1. String masking on raw JSON with PII smuggled under protected keys
    poisoned_json = '{"amount":"4111111111111111","session_id":"x@example.test","balance":"5420.75"}'
    masked_json = mask_sensitive_text(poisoned_json)
    assert "4111111111111111" not in masked_json
    assert "****-****-****-1111" in masked_json
    assert "x@example.test" not in masked_json
    assert "[REDACTED_EMAIL]" in masked_json
    assert '"balance":"5420.75"' in masked_json

    # 2. Valid monetary & identifier values remain intact
    safe_json = '{"amount":"5420.75","balance":"-480.00","rate":"0.920000","session_id":"sess-abc-123"}'
    assert mask_sensitive_text(safe_json) == safe_json

    # 3. Structured audit logging via log_audit_event() masks PII inside protected payload keys
    audit_file = tmp_path / "d4_audit.jsonl"
    log_audit_event(
        correlation_id="corr-d4-test",
        cif_number="CIF10001",
        event_type="d4_probe",
        tools_called=[],
        latency_ms=1.0,
        guardrail_flags=[],
        payload={
            "amount": "4111111111111111",
            "session_id": "x@example.test",
            "account_id": "ACCT-1001-8842",
            "valid_amount": "5420.75",
            "balance": "1820.00",
            "trace_id": "trace-safe-01",
        },
        audit_path=audit_file,
    )
    raw_audit = audit_file.read_text(encoding="utf-8")
    assert "4111111111111111" not in raw_audit
    assert "x@example.test" not in raw_audit
    assert "ACCT-1001-8842" not in raw_audit
    assert "****-****-****-1111" in raw_audit
    assert "[REDACTED_EMAIL]" in raw_audit
    assert "ACCT-****-8842" in raw_audit
    assert '"balance": "1820.00"' in raw_audit
    assert '"trace_id": "trace-safe-01"' in raw_audit


@pytest.mark.asyncio
async def test_d1_account_mcp_token_requires_parent_session_binding() -> None:
    """D1: Account MCP JWTs and call_account_tool() must strictly require parent-session binding."""
    import time

    from backend.mcp_client import MCPClientManager

    # 1. create_mcp_token rejects missing/empty/malformed parent_token_hash or missing parent_exp
    with pytest.raises(ValueError):
        create_mcp_token("CIF10001", trace_id="d1-no-parent")
    with pytest.raises(ValueError):
        create_mcp_token("CIF10001", trace_id="d1-short-hash", parent_token_hash="abc", parent_exp=int(time.time()) + 60)

    # 2. verify_mcp_token rejects a validly signed MCP JWT crafted without `pth`
    now_ts = int(time.time())
    unbound_jwt = jwt.encode(
        {
            "sub": "CIF10001",
            "aud": "account-mcp",
            "typ": "mcp_access",
            "trace_id": "d1-unbound",
            "jti": "jti-d1-unbound",
            "iat": now_ts,
            "exp": now_ts + 120,
        },
        settings.get_mcp_jwt_secret(),
        algorithm="HS256",
    )
    with pytest.raises(jwt.InvalidTokenError):
        verify_mcp_token(unbound_jwt)

    # 3. call_account_tool raises ValueError(UNAUTHORIZED...) when session_token is None or empty
    mgr = MCPClientManager()
    await mgr.start()
    try:
        with pytest.raises(ValueError, match="UNAUTHORIZED"):
            await mgr.call_account_tool("get_account_balance", {}, "CIF10001", "d1-none")
        with pytest.raises(ValueError, match="UNAUTHORIZED"):
            await mgr.call_account_tool("get_account_balance", {}, "CIF10001", "d1-empty", session_token="   ")
    finally:
        await mgr.close()


def test_d2_lost_revoked_tokens_table_recovery_invalidates_pre_loss_tokens(tmp_path: Path) -> None:
    """D2: Recreating a missing revoked_tokens table on an existing DB advances min_valid_iat."""
    from data.seed_db import seed

    db_file = tmp_path / "r11_d2_recovery.db"
    seed(db_path=db_file)

    pre_loss_tok = create_cif_token("CIF10001")
    revoke_token(pre_loss_tok, db_path=db_file)
    clear_revoked_tokens_cache()
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(pre_loss_tok, db_path=db_file)

    # Simulate loss of revoked_tokens table on existing DB while preserving customers
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("DROP TABLE revoked_tokens")
        conn.commit()
    finally:
        conn.close()

    # Recovery migration must recreate revoked_tokens + advance min_valid_iat
    ensure_db_schema_migrated(db_file)
    clear_revoked_tokens_cache()

    conn_check = sqlite3.connect(db_file)
    try:
        row = conn_check.execute(
            "SELECT meta_value FROM revocation_meta WHERE meta_key = 'min_valid_iat'"
        ).fetchone()
        assert row is not None and int(row[0]) > 0
    finally:
        conn_check.close()

    # Pre-loss token remains rejected even though revoked_tokens was recreated empty!
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(pre_loss_tok, db_path=db_file)

    # Fresh post-recovery session token succeeds cleanly
    post_recovery_tok = create_cif_token("CIF10001")
    assert verify_cif_token(post_recovery_tok, db_path=db_file) == "CIF10001"


def test_d3_protected_json_fields_mask_compact_phone_numbers(tmp_path: Path) -> None:
    """D3: Compact 10-digit phone numbers under protected JSON/audit keys must be masked."""
    poisoned = '{"amount":"9845011223","session_id":"9845011223","trace_id":"555-234-5678"}'
    masked = mask_sensitive_text(poisoned)
    assert "9845011223" not in masked
    assert "555-234-5678" not in masked
    assert "******1223" in masked
    assert "******5678" in masked

    safe = '{"amount":"5420.75","balance":"-480.00","rate":"0.920000","fee":"15240","session_id":"sess-abc-123"}'
    assert mask_sensitive_text(safe) == safe

    audit_file = tmp_path / "d3_phone_audit.jsonl"
    log_audit_event(
        correlation_id="corr-d3-phone",
        cif_number="CIF10001",
        event_type="d3_probe",
        tools_called=[],
        latency_ms=1.0,
        guardrail_flags=[],
        payload={
            "amount": "9845011223",
            "session_id": "9845011223",
            "trace_id": "+91-9845011223",
            "balance": "5420.75",
            "account_id": "ACC-A1",
        },
        audit_path=audit_file,
    )
    raw_audit = audit_file.read_text(encoding="utf-8")
    assert "9845011223" not in raw_audit
    assert "******1223" in raw_audit
    assert '"balance": "5420.75"' in raw_audit
    assert '"account_id": "ACC-A1"' in raw_audit


def test_d3_missing_min_valid_iat_row_on_existing_db_advances_cutoff_monotonically(tmp_path: Path) -> None:
    """D3: Dropping min_valid_iat or revocation_meta on an existing DB must advance floor monotonically and enforce SQL triggers."""
    import time

    from data.seed_db import seed

    db_file = tmp_path / "r12_d3_monotonic.db"
    seed(db_path=db_file)

    pre_tok = create_cif_token("CIF10001")
    pre_iat = int(jwt.decode(pre_tok, options={"verify_signature": False})["iat"])
    assert verify_cif_token(pre_tok, db_path=db_file) == "CIF10001"

    # Case 1: Only min_valid_iat row deleted while revoked_tokens & customers stay intact
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("DROP TRIGGER IF EXISTS trg_revocation_meta_no_delete")
        conn.execute("DELETE FROM revocation_meta WHERE meta_key = 'min_valid_iat'")
        conn.commit()
    finally:
        conn.close()

    ensure_db_schema_migrated(db_file)
    clear_revoked_tokens_cache()

    conn_check = sqlite3.connect(db_file)
    try:
        row = conn_check.execute(
            "SELECT meta_value FROM revocation_meta WHERE meta_key = 'min_valid_iat'"
        ).fetchone()
        assert row is not None and int(row[0]) > pre_iat
        # Triggers must reject direct downgrade or deletion of min_valid_iat
        with pytest.raises(sqlite3.IntegrityError):
            conn_check.execute("UPDATE revocation_meta SET meta_value = '0' WHERE meta_key = 'min_valid_iat'")
        with pytest.raises(sqlite3.IntegrityError):
            conn_check.execute("DELETE FROM revocation_meta WHERE meta_key = 'min_valid_iat'")
    finally:
        conn_check.close()

    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(pre_tok, db_path=db_file)
    post_tok = create_cif_token("CIF10001")
    assert verify_cif_token(post_tok, db_path=db_file) == "CIF10001"

    # Case 2: Entire revocation_meta table dropped on existing DB must also advance floor (never write '0')
    pre_tok_2 = create_cif_token("CIF10001")
    conn2 = sqlite3.connect(db_file)
    try:
        conn2.execute("DROP TABLE revocation_meta")
        conn2.commit()
    finally:
        conn2.close()

    ensure_db_schema_migrated(db_file)
    clear_revoked_tokens_cache()
    with pytest.raises(jwt.InvalidTokenError):
        verify_cif_token(pre_tok_2, db_path=db_file)

    # Case 3: Existing valid future cutoff ahead of current clock must remain monotonic when revoked_tokens recovers
    future_cutoff = int(time.time()) + 3600
    conn3 = sqlite3.connect(db_file)
    try:
        conn3.execute(
            "UPDATE revocation_meta SET meta_value = ? WHERE meta_key = 'min_valid_iat'",
            (str(future_cutoff),),
        )
        conn3.execute("DROP TABLE revoked_tokens")
        conn3.commit()
    finally:
        conn3.close()

    ensure_db_schema_migrated(db_file)
    conn4 = sqlite3.connect(db_file)
    try:
        kept_row = conn4.execute(
            "SELECT meta_value FROM revocation_meta WHERE meta_key = 'min_valid_iat'"
        ).fetchone()
        assert kept_row is not None and int(kept_row[0]) == future_cutoff
    finally:
        conn4.close()



