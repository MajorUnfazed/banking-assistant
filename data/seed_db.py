"""Deterministic synthetic banking database seeder for sandbox and testing."""

import sqlite3
from pathlib import Path

from shared.config import settings
from shared.security import (
    compute_email_blind_index,
    encrypt_card_number,
    encrypt_pii_field,
    get_logger,
    hash_password,
)

logger = get_logger("seed_db")

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

DROP TABLE IF EXISTS revocation_meta;
DROP TABLE IF EXISTS revoked_tokens;
DROP TABLE IF EXISTS chat_messages;
DROP TABLE IF EXISTS transactions;
DROP TABLE IF EXISTS cards;
DROP TABLE IF EXISTS accounts;
DROP TABLE IF EXISTS customers;

CREATE TABLE customers (
    cif_number TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    email_hash TEXT NOT NULL UNIQUE,
    mobile_number TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    segment TEXT NOT NULL CHECK (
        segment IN ('Retail', 'Premier', 'Senior Citizen', 'Corporate Salary', 'NRI')
    )
);

CREATE TABLE accounts (
    account_id TEXT PRIMARY KEY,
    cif_number TEXT NOT NULL,
    account_number TEXT NOT NULL UNIQUE,
    account_type TEXT NOT NULL CHECK (
        account_type IN ('SAVINGS', 'CURRENT', 'NRE_SAVINGS', 'FIXED_DEPOSIT')
    ),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    balance TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'FROZEN', 'CLOSED')),
    UNIQUE (account_id, cif_number),
    FOREIGN KEY (cif_number) REFERENCES customers(cif_number)
);

CREATE TABLE cards (
    card_id TEXT PRIMARY KEY,
    cif_number TEXT NOT NULL,
    card_type TEXT NOT NULL CHECK (card_type IN ('DEBIT', 'CREDIT')),
    card_tier TEXT NOT NULL DEFAULT 'CLASSIC',
    card_last4 TEXT NOT NULL CHECK (length(card_last4) = 4),
    encrypted_card_number TEXT NOT NULL,
    credit_limit TEXT,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'FROZEN', 'BLOCKED', 'CLOSED')),
    FOREIGN KEY (cif_number) REFERENCES customers(cif_number)
);

CREATE TABLE transactions (
    transaction_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    cif_number TEXT NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    tx_type TEXT NOT NULL CHECK (tx_type IN ('DEBIT', 'CREDIT')),
    category TEXT NOT NULL DEFAULT 'GENERAL',
    merchant TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('COMPLETED', 'PENDING', 'FAILED')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (account_id, cif_number) REFERENCES accounts(account_id, cif_number),
    FOREIGN KEY (cif_number) REFERENCES customers(cif_number)
);

CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cif_number TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (cif_number) REFERENCES customers(cif_number)
);

CREATE TABLE revoked_tokens (
    token_hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL
);

CREATE TABLE revocation_meta (
    meta_key TEXT PRIMARY KEY,
    meta_value TEXT NOT NULL
);

INSERT INTO revocation_meta (meta_key, meta_value) VALUES ('min_valid_iat', '0');

CREATE TRIGGER trg_revocation_meta_monotonic_update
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
END;

CREATE TRIGGER trg_revocation_meta_no_delete
BEFORE DELETE ON revocation_meta
WHEN OLD.meta_key = 'min_valid_iat'
BEGIN
    SELECT RAISE(ABORT, 'min_valid_iat cannot be deleted');
END;

CREATE INDEX idx_accounts_cif ON accounts(cif_number);
CREATE INDEX idx_cards_cif ON cards(cif_number);
CREATE INDEX idx_transactions_cif_created ON transactions(cif_number, created_at DESC);
CREATE INDEX idx_transactions_acct_created ON transactions(account_id, created_at DESC);
CREATE INDEX idx_chat_cif_session ON chat_messages(cif_number, session_id, id);
CREATE INDEX idx_revoked_expires ON revoked_tokens(expires_at);
"""


def seed(db_path: Path | None = None) -> Path:
    """Create and seed the synthetic banking SQLite database with encrypted PANs."""
    target_path = db_path if db_path is not None else settings.get_database_path()
    target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target_path, timeout=5.0)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(SCHEMA_SQL)

        raw_customers = [
            ("CIF10001", "Aarav Menon", "aarav@sandbox.bank", "+91-9845011223", hash_password("demo123"), "Retail"),
            ("CIF10002", "Priya Nair", "priya@sandbox.bank", "+91-9845099887", hash_password("demo123"), "Premier"),
            ("CIF10003", "Rohan Verma", "rohan@sandbox.bank", "+91-9845055443", hash_password("demo123"), "Retail"),
            ("CIF10004", "Meera Iyer", "meera@sandbox.bank", "+91-9845077661", hash_password("demo123"), "Senior Citizen"),
            ("CIF10005", "Vikram Rao", "vikram@sandbox.bank", "+91-9845033229", hash_password("demo123"), "Corporate Salary"),
            ("CIF10006", "Ananya Kapoor", "ananya@sandbox.bank", "+44-7700900412", hash_password("demo123"), "NRI"),
        ]
        customers = [
            (
                cif,
                encrypt_pii_field(full_name),
                encrypt_pii_field(email),
                compute_email_blind_index(email),
                encrypt_pii_field(mobile),
                pw_hash,
                segment,
            )
            for cif, full_name, email, mobile, pw_hash, segment in raw_customers
        ]
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?)",
            customers,
        )

        raw_accounts = [
            ("ACC-A1", "CIF10001", "ACCT-1001-8842", "SAVINGS", "USD", "5420.75", "ACTIVE"),
            ("ACC-A2", "CIF10001", "ACCT-1001-9910", "CURRENT", "USD", "1820.00", "ACTIVE"),
            ("ACC-P1", "CIF10002", "ACCT-2002-4419", "SAVINGS", "USD", "19850.40", "ACTIVE"),
            ("ACC-P2", "CIF10002", "ACCT-2002-4499", "CURRENT", "USD", "1250.00", "FROZEN"),
            ("ACC-R1", "CIF10003", "ACCT-3003-7731", "CURRENT", "EUR", "3100.25", "ACTIVE"),
            ("ACC-S1", "CIF10004", "ACCT-4004-6120", "SAVINGS", "USD", "42500.00", "ACTIVE"),
            ("ACC-V1", "CIF10005", "ACCT-5005-3390", "CURRENT", "USD", "8940.50", "ACTIVE"),
            ("ACC-N1", "CIF10006", "ACCT-6006-9412", "NRE_SAVINGS", "USD", "28600.00", "ACTIVE"),
        ]
        accounts = [
            (acct_id, cif, encrypt_pii_field(acct_num), acct_type, ccy, encrypt_pii_field(bal), status)
            for acct_id, cif, acct_num, acct_type, ccy, bal, status in raw_accounts
        ]
        conn.executemany(
            "INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?, ?)",
            accounts,
        )

        raw_cards = [
            ("CRD-101", "CIF10001", "CREDIT", "CASHBACK", "4242", "4000-0000-0000-4242", "5000.00", "ACTIVE"),
            ("CRD-201", "CIF10002", "CREDIT", "PREMIER", "8811", "4000-0000-0000-8811", "15000.00", "ACTIVE"),
            ("CRD-202", "CIF10002", "DEBIT", "PLATINUM", "7721", "4000-0000-0000-7721", None, "ACTIVE"),
            ("CRD-301", "CIF10003", "DEBIT", "CLASSIC", "3109", "4000-0000-0000-3109", None, "ACTIVE"),
            ("CRD-401", "CIF10004", "DEBIT", "GOLD", "6120", "4000-0000-0000-6120", None, "ACTIVE"),
            ("CRD-501", "CIF10005", "CREDIT", "GOLD", "5509", "4000-0000-0000-5509", "10000.00", "ACTIVE"),
            ("CRD-502", "CIF10005", "DEBIT", "GOLD", "3390", "4000-0000-0000-3390", None, "ACTIVE"),
            ("CRD-601", "CIF10006", "DEBIT", "PLATINUM", "9412", "4000-0000-0000-9412", None, "ACTIVE"),
        ]
        cards = [
            (
                card_id,
                cif,
                card_type,
                card_tier,
                last4,
                encrypt_card_number(pan),
                encrypt_pii_field(limit) if limit is not None else None,
                status,
            )
            for card_id, cif, card_type, card_tier, last4, pan, limit, status in raw_cards
        ]
        conn.executemany(
            "INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            cards,
        )

        # 36 realistic transactions across 90 days (preserving TXN-9001..TXN-9011 intact)
        raw_transactions = [
            # CIF10001 (Aarav Menon — Retail, ACC-A1 & ACC-A2)
            ("TXN-9002", "ACC-A1", "CIF10001", "-480.00", "USD", "DEBIT", "TRAVEL", "Apex Airlines", "PENDING", "2026-11-26T14:40:00Z"),
            ("TXN-9001", "ACC-A1", "CIF10001", "-125.50", "USD", "DEBIT", "GROCERIES", "Metro Grocery", "COMPLETED", "2026-11-24T10:15:00Z"),
            ("TXN-9003", "ACC-A2", "CIF10001", "2500.00", "USD", "CREDIT", "SALARY", "Payroll Deposit", "COMPLETED", "2026-11-20T09:00:00Z"),
            ("TXN-9012", "ACC-A1", "CIF10001", "-89.20", "USD", "DEBIT", "UTILITIES", "GridPower Electric", "COMPLETED", "2026-11-15T08:12:00Z"),
            ("TXN-9013", "ACC-A1", "CIF10001", "-42.75", "USD", "DEBIT", "DINING", "Harbor Bistro", "COMPLETED", "2026-11-09T20:05:00Z"),
            ("TXN-9014", "ACC-A2", "CIF10001", "-310.00", "USD", "DEBIT", "TRANSFER", "Domestic Wire Out", "COMPLETED", "2026-10-28T15:30:00Z"),
            ("TXN-9015", "ACC-A1", "CIF10001", "16.40", "USD", "CREDIT", "INTEREST", "Monthly Savings Interest", "COMPLETED", "2026-10-31T23:55:00Z"),
            ("TXN-9016", "ACC-A2", "CIF10001", "2500.00", "USD", "CREDIT", "SALARY", "Payroll Deposit", "COMPLETED", "2026-10-20T09:00:00Z"),
            ("TXN-9017", "ACC-A1", "CIF10001", "-118.90", "USD", "DEBIT", "GROCERIES", "Metro Grocery", "COMPLETED", "2026-10-12T17:45:00Z"),
            ("TXN-9018", "ACC-A2", "CIF10001", "-65.00", "USD", "DEBIT", "UTILITIES", "FiberNet Broadband", "FAILED", "2026-09-29T12:00:00Z"),
            # CIF10002 (Priya Nair — Premier, ACC-P1 & ACC-P2 FROZEN)
            ("TXN-9005", "ACC-P1", "CIF10002", "-60.00", "USD", "DEBIT", "UTILITIES", "City Utilities", "FAILED", "2026-11-27T08:05:00Z"),
            ("TXN-9004", "ACC-P1", "CIF10002", "-950.00", "USD", "DEBIT", "SHOPPING", "Global Electronics", "COMPLETED", "2026-11-25T16:10:00Z"),
            ("TXN-9019", "ACC-P1", "CIF10002", "8500.00", "USD", "CREDIT", "SALARY", "Executive Advisory Retainer", "COMPLETED", "2026-11-18T10:00:00Z"),
            ("TXN-9020", "ACC-P1", "CIF10002", "-1240.00", "USD", "DEBIT", "TRAVEL", "Grand Horizon Hotel", "COMPLETED", "2026-11-05T13:22:00Z"),
            ("TXN-9021", "ACC-P1", "CIF10002", "-320.00", "USD", "DEBIT", "DINING", "Saffron Fine Dining", "COMPLETED", "2026-10-22T21:15:00Z"),
            ("TXN-9022", "ACC-P2", "CIF10002", "-150.00", "USD", "DEBIT", "TRANSFER", "Legacy Standing Order", "FAILED", "2026-10-10T06:00:00Z"),
            ("TXN-9023", "ACC-P1", "CIF10002", "72.15", "USD", "CREDIT", "INTEREST", "Premier Savings Yield", "COMPLETED", "2026-09-30T23:55:00Z"),
            # CIF10003 (Rohan Verma — Retail, ACC-R1 EUR)
            ("TXN-9006", "ACC-R1", "CIF10003", "-210.00", "EUR", "DEBIT", "TRAVEL", "EuroRail Pass", "COMPLETED", "2026-11-23T11:30:00Z"),
            ("TXN-9024", "ACC-R1", "CIF10003", "1850.00", "EUR", "CREDIT", "SALARY", "Berlin Consulting Payout", "COMPLETED", "2026-11-15T09:15:00Z"),
            ("TXN-9025", "ACC-R1", "CIF10003", "-94.60", "EUR", "DEBIT", "GROCERIES", "Alpen Markt", "COMPLETED", "2026-11-02T18:10:00Z"),
            ("TXN-9026", "ACC-R1", "CIF10003", "-55.00", "EUR", "DEBIT", "UTILITIES", "EuroTel Mobile", "PENDING", "2026-10-19T14:20:00Z"),
            ("TXN-9027", "ACC-R1", "CIF10003", "-120.00", "EUR", "DEBIT", "DINING", "Rhein Cafe", "COMPLETED", "2026-09-25T19:40:00Z"),
            # CIF10004 (Meera Iyer — Senior Citizen, ACC-S1)
            ("TXN-9008", "ACC-S1", "CIF10004", "-64.20", "USD", "DEBIT", "HEALTHCARE", "Wellness Pharmacy", "COMPLETED", "2026-11-27T11:20:00Z"),
            ("TXN-9007", "ACC-S1", "CIF10004", "189.58", "USD", "CREDIT", "INTEREST", "Senior FD Monthly Payout", "COMPLETED", "2026-11-25T07:00:00Z"),
            ("TXN-9028", "ACC-S1", "CIF10004", "-112.40", "USD", "DEBIT", "GROCERIES", "GreenLeaf Market", "COMPLETED", "2026-11-11T10:35:00Z"),
            ("TXN-9029", "ACC-S1", "CIF10004", "189.58", "USD", "CREDIT", "INTEREST", "Senior FD Monthly Payout", "COMPLETED", "2026-10-25T07:00:00Z"),
            ("TXN-9030", "ACC-S1", "CIF10004", "-215.00", "USD", "DEBIT", "HEALTHCARE", "City Diagnostics Lab", "COMPLETED", "2026-10-08T09:50:00Z"),
            # CIF10005 (Vikram Rao — Corporate Salary, ACC-V1)
            ("TXN-9010", "ACC-V1", "CIF10005", "-142.00", "USD", "DEBIT", "DINING", "Skyline Dining & Lounge", "COMPLETED", "2026-11-28T19:45:00Z"),
            ("TXN-9009", "ACC-V1", "CIF10005", "6200.00", "USD", "CREDIT", "SALARY", "TechCorp Monthly Salary", "COMPLETED", "2026-11-25T08:30:00Z"),
            ("TXN-9031", "ACC-V1", "CIF10005", "-890.00", "USD", "DEBIT", "TRAVEL", "CloudWings Airways", "COMPLETED", "2026-11-14T16:15:00Z"),
            ("TXN-9032", "ACC-V1", "CIF10005", "6200.00", "USD", "CREDIT", "SALARY", "TechCorp Monthly Salary", "COMPLETED", "2026-10-25T08:30:00Z"),
            ("TXN-9033", "ACC-V1", "CIF10005", "-78.50", "USD", "DEBIT", "UTILITIES", "Metro Gas & Power", "COMPLETED", "2026-10-05T11:00:00Z"),
            # CIF10006 (Ananya Kapoor — NRI, ACC-N1)
            ("TXN-9011", "ACC-N1", "CIF10006", "4000.00", "USD", "CREDIT", "TRANSFER", "Overseas SWIFT Remittance", "COMPLETED", "2026-11-26T13:10:00Z"),
            ("TXN-9034", "ACC-N1", "CIF10006", "-500.00", "USD", "DEBIT", "TRANSFER", "Family NRE Support Transfer", "COMPLETED", "2026-11-12T15:00:00Z"),
            ("TXN-9035", "ACC-N1", "CIF10006", "3500.00", "USD", "CREDIT", "TRANSFER", "Overseas SWIFT Remittance", "COMPLETED", "2026-10-26T13:05:00Z"),
            ("TXN-9036", "ACC-N1", "CIF10006", "-180.00", "USD", "DEBIT", "INVESTMENT", "NRI Mutual Fund SIP", "PENDING", "2026-10-04T06:30:00Z"),
        ]
        transactions = [
            (
                tx_id,
                acct_id,
                cif,
                encrypt_pii_field(amount),
                ccy,
                tx_type,
                category,
                encrypt_pii_field(merchant),
                status,
                created_at,
            )
            for tx_id, acct_id, cif, amount, ccy, tx_type, category, merchant, status, created_at in raw_transactions
        ]
        conn.executemany(
            "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            transactions,
        )

        conn.commit()
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()

    logger.info("Seeded synthetic banking database at %s", target_path)
    logger.info("Masking check: card=4000-0000-0000-4242 acct=ACCT-1001-8842 mobile=+91-9845011223")
    return target_path


if __name__ == "__main__":
    seed()
