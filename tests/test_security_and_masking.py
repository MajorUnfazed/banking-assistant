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
    is_token_revoked,
    mask_sensitive_text,
    revoke_token,
    verify_cif_token,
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

    # Regression: hex/numeric trace IDs and 10+ digit FX outputs must NEVER be corrupted!
    json_line = '{"correlation_id": "123456789012", "session_id": "sess-998877665575", "converted_amount": "1524000000"}'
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
    token = create_mcp_token("CIF10002", trace_id="trace-abc", expires_minutes=2)
    cif, trace_id = verify_mcp_token(token)
    assert cif == "CIF10002"
    assert trace_id == "trace-abc"

    session_jwt = create_cif_token("CIF10002")
    with pytest.raises(jwt.InvalidTokenError):
        verify_mcp_token(session_jwt)

    expired_mcp = create_mcp_token("CIF10002", trace_id="trace-exp", expires_minutes=-1)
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
    assert parsed["cif_number"] == "CIF10001"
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
