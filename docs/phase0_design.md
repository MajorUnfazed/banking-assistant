# Architecture, Technical Design & Contracts — Phases 1 & 2

**Project:** Horizon Sandbox Bank — Intelligent Conversational Banking Assistant  
**Updated:** 2026-12-04 (Synchronized with Round 12 hardening `D1`–`D8` implementation)

---

## 1. Layered Module Architecture (Zero Circular Coupling)

```
shared/                         # Low-level core (no imports from backend/rag/mcp_servers)
├── config.py                   # Validated pydantic-settings (RAG_REFERENCE_DATE="today" default; pinned "2026-12-02" in sandbox eval/tests), role-scoped secrets (HORIZON_SERVICE_ROLE / HORIZON_SETTINGS_NO_ENV_FILE)
├── security.py                 # Lazy Fernet (PAN + enc:v1: columns + HMAC email blind index), 600k PBKDF2, HS256 JWT + revocation_meta min_valid_iat recovery floor + mandatory pth & clamped parent_exp MCP delegation, logout retry check, CANONICAL_DOC_VERSION_RE, tightened compact-phone & decimal JSON/audit masking (_is_safe_exempt_field_value), dot/Amex/context PII masking, CIF audit pseudonymization
└── fx_state.py                 # PID+UUID atomic runtime FX stale/outage override store

data/                           # Synthetic SQLite ledger & multi-format public policy corpus
├── seed_db.py                  # 6 encrypted CIFs (email_hash blind index), 8 encrypted accounts (incl. FROZEN), 8 encrypted cards, 36 txns, revoked_tokens, revocation_meta (min_valid_iat) + monotonic SQLite UPDATE/DELETE triggers, WAL
├── generate_sample_pdf.py      # Generates 7 multi-page banking PDF brochures with clean xref offsets (.gitattributes binary)
└── corpus/                     # 27 files: 18 .md, 1 .html (with <table>), 1 .txt, 7 .pdf (71 token-bounded chunks)

rag/                            # Phase 1 — Hybrid Neural-Reranked Temporal RAG Pipeline
├── ingest.py                   # YAML (strict ValueError)/HTML-table/PDF/TXT parsers (zero fabricated lifecycle defaults; required document_id/CANONICAL_DOC_VERSION_RE version/effective_date/validity_status), CHUNKER_VERSION="v2.4", strict <=240-token cap (header <=80 + binary word split), metadata+text content_hash, amends_topics, Path.resolve() release & unconditional HNSW cleanup
├── bm25.py                     # Pure-Python BM25Okapi inverted index with stemming, banking synonyms (incl. dispute acknowledgment/written) & coverage
├── temporal.py                 # Temporal intent extraction (_collect_normalized_date_endpoints() normalizing mixed-precision ISO/MDY/DMY, Month-Year & Year bounds for extract_version_diff_upper_date() and extract_temporal_intent()) & all-status effective-date bounds
├── grounding.py                # Corpus-driven OOC entity grounding & clause-level topic-scoped active numeric/time/duration conflict detector
└── retriever.py                # Chroma HNSW collection.query() + BM25 + RRF + CrossEncoder reranker, strong_ce_rescue, check_query_grounding(), & amends_topics metadata roll-forward

mcp_servers/                    # Phase 2 — Isolated FastMCP 4 JSON-RPC stdio Servers
├── fx_server.py                # Live ECB/Frankfurter API parsed via raw-JSON Decimal (strict base=USD, Decimal("1") check, strict YYYY-MM-DD non-future UTC date <=5d, FX_LIVE_STALE_OBSERVATION_SOURCE, unconditional 24h ceiling above TTL & stale cache) + PEGGED_CURRENCIES={"AED"} attribution, pre-rounding Decimal ISO-4217, 3 tools
└── account_server.py           # DB-exists pre-check + strict ?mode=ro SQLite, split-key + mandatory pth/min_valid_iat MCP JWT & parent revocation verify, decrypts all financial/PII columns, Python literal merchant_query filter, 4 read-only tools

backend/                        # FastAPI Boundary & Agent Orchestration
├── main.py                     # Modular route groups, lifespan ensure_db_schema_migrated(), retry-resilient 503 logout revocation, pseudonymized audit logs, synchronized canonical account (10/60s) + per-IP (25/60s) rate limits w/ Retry-After
├── orchestrator.py             # Dynamic tool-server routing, parent session_token threading across all fallbacks, pre-rewrite check_query_grounding() OOC guard + unrelated-helper vs composite partial OOC policy abstention (PARTIAL_OOC_POLICY_ABSTENTION), final-step revision + cit_check.is_verified fail-closed FAIL_CLOSED_UNVERIFIED_OUTPUT gate (incl. _run_deterministic RAG), detailed FX conversion ToolExecutionEvent summary
├── deterministic_fallback.py   # Modular real-tool composite multi-tool fallback engine (strict requested_type account matching, companion RAG, sanitized errors)
├── mcp_client.py               # Least-privilege per-server allowlisted subprocess env propagating resolved .env settings (_build_fx_mcp_env / _build_account_mcp_env), mandatory session_token & parent-bound MCP JWT minting, _PersistentServerWorker
├── guardrails.py               # Input screening, strip_model_thoughts(), deterministic 3-layer verify_citations() (CANONICAL_DOC_VERSION_RE authenticity + shorthand section isolation, Decimal/signed/multi-tier/cited-section numeric grounding, sentence-scoped section-bound POLARITY_CONTRADICTION & tier/scope/direction-bound UNGROUNDED_ABSOLUTE_CLAIM via .is_verified — non-NLI)
├── db.py                       # SQLite queries, transactional ensure_db_schema_migrated() w/ monotonic min_valid_iat advancement across missing revoked_tokens/revocation_meta/min_valid_iat + SQLite UPDATE/DELETE triggers + logical VACUUM/WAL compaction, full enc:v1: encryption/decryption (incl. balances, limits, txns, metadata_json), CIF-scoped demo rollback helpers
├── schemas.py                  # Pydantic v2 REST request/response contracts
└── audit.py                    # Pseudonymized & masked JSONL API audit logger (logs/audit.jsonl)

eval/ & scripts/                # Evaluation & Standalone Midpoint Demonstration
├── eval/rag_eval_dataset.json  # 65 labeled queries (policy, accounts, loans, cards, colloquial, temporal, comparison, OOC)
├── eval/run_eval.py            # Clean-clone auto-seed/ingest, Recall@5/Hit@1/MRR/NDCG@5/Precision@k, 10/10 PII recall + 15-case Stratified Live-LLM Benchmark (ordered tool checks + strict correlated L14 raw ACC-A2 $1,820.00 USD + USD->EUR 1674.40 trace validation)
└── scripts/demo_midpoint.py    # Backend-only CLI walkthrough verifying /api/auth/me + 16 live turns, structured-evidence-only Turn 4.1 FX provenance label & correlation-ID-filtered audit excerpts, saving docs/midpoint_demo_transcript.md
```

---

## 2. Phase 1 RAG Design Rationale

### 2.1 Multi-Format Ingestion & Token-Aware Chunking (`rag/ingest.py`)
- **Formats:** `.md` (PyYAML `yaml.safe_load` frontmatter, `##` & `###` section paths), `.html`/`.htm` (BeautifulSoup stripping `script/style/nav/footer`, preserving `h1..h6`/non-`<section>` blocks and lowercase `<meta>` tags, deduplicating nested `<section>` tags, converting `<table>` into atomic pipe-delimited rows, and preserving `<dl>`/`<div>`/`<p>`/`<li>`), `.txt` (strict `document_id` / multi-key header threshold + paragraph/section split), and `.pdf` (`pypdf` with generic repeated running header/footer removal, generic ALL-CAPS & numbered multi-section-per-page splitting, and expanded compound-prefix-safe soft-hyphen unwrapping), discovered recursively via `rglob("*")`.
- **Token Budget (`<= 240` tokens incl. contextual header):** `all-MiniLM-L6-v2` silently truncates inputs exceeding `256` WordPiece tokens. `_chunk_section_text_tokens()` and `_hard_cap_chunk()` cap headers (`<= 80` tokens via `_cap_header_prefix()`), measure exact tokenizer length of `header_prefix + body`, split strictly on sentence/bullet boundaries (`max_tokens=200`, `overlap_tokens=30`), and binary-search character slices on unbroken tokens (`_split_long_word_by_tokens()`). Verified invariant across all **71** chunks: **`max_tokens = 224 <= 240` (zero truncated chunks)**.
- **Honest Page Metadata, Strict YAML & Lifecycle Validation:** PDF chunks store real 1-based page numbers (`page >= 1`, `.gitattributes` `binary` preserving xref offsets); pageless `.md`/`.html`/`.txt` chunks store `page = 0` in Chroma and expose `page = None` in `RetrievedChunk` / `CitationItem`. Parsers leave omitted lifecycle metadata empty (`""`) with zero fabricated defaults, and `_validate_document_metadata()` raises `ValueError` at ingest time for missing/invalid `document_id`, `version`, `validity_status`, ISO `effective_date`, or `expiry_date < effective_date` (while `is_chunk_effective_on()` fails closed on unknown statuses or invalid dates). Chunk IDs include document version (`{doc_id}__v{version}__c{idx:02d}`) so multiple versions coexist cleanly.
- **Idempotent Incremental Sync & Lifecycle:** Each chunk stores metadata-inclusive `content_hash` (canonical JSON over `{text, deterministic metadata}` excluding `ingested_at`/`content_hash`), `amends_topics`, `source_path`, `ingested_at`, `expiry_date`, `chunk_index`, and `total_chunks`. `ingest_corpus(reset=False)` deletes orphaned chunks and upserts metadata-only or text changes cleanly (auto-resetting on chunker or model drift); `needs_reingest()` checks `.corpus_manifest.json` against live corpus file hashes, **`CHUNKER_VERSION = "v2.4"`**, and **`embedding_model`**; `delete_document()` deletes by `document_id` and cleans both `source_path` and `source` keys (with legacy basename fallback for nested subdirectories) in the manifest; `_release_chroma_system()` matches via `Path.resolve()` equality and `_cleanup_orphaned_hnsw_dirs()` runs on **both** `reset=True` and `reset=False` (verified single UUID directory).

### 2.2 Hybrid Retrieval & Neural Reranking (`Chroma HNSW` + `BM25Okapi` + `RRF` + `CrossEncoder`) (`rag/bm25.py`, `rag/grounding.py`, `rag/retriever.py`)
- **Why True Hybrid + Cross-Encoder Reranking:** Dense-only top-k misses exact policy IDs (`POL-WIRE-002`) and shorthand (`CD`, `NRE`). Real ChromaDB HNSW vector search (`collection.query()`) runs alongside our pure-Python `BM25Index`, candidates are fused via Reciprocal Rank Fusion (`RRF_k = 60`), and the top-8 active candidates are reranked locally by `cross-encoder/ms-marco-MiniLM-L-6-v2` (`rag_reranker_min_logit = -3.5`, with exact multi-token BM25 phrase rescue), while un-reranked rank-9+ candidates receive calibrated tail scores and active-vs-inactive comparisons use apples-to-apples pre-rerank `hybrid_score` + `dense_score >= 0.50` and `bm25_score >= 0.30` floors on expired-only abstention.
- **Coverage-Weighted Scoring & Corpus-Driven OOC Grounding (`rag/grounding.py`):** Raw BM25 is weighted by query-term coverage (`0.25 + 0.75 * coverage`) using raw and stemmed synonym lookups, while `check_corpus_entity_grounding()` strips negative `"does not include"` / `"not available for"` clauses and dynamically checks external proper nouns (with relationship, holiday, 3-token dispute-merchant, travel-query, and sovereign `_ISO_COUNTRY_NAMES` wire exemptions), `<modifier> <banking_head_noun>` / attribute-noun phrases (clause-scoped across commas, catching `IRA CD`, `business checking`, `Horizon Business Savings Account`, `Debit Card APR`, `staking`), lowercase fintech/crypto user-action inquiries (`_USER_ACTION_FEATURE_RE` with `.isdigit()` guard), and comparison queries (`use_reranker=True`) directly against the indexed corpus vocabulary.
- **Comparison, Personalization & Thread-Safe Cache:** Multi-product comparisons dynamically match corpus `product_name` values + aliases with round-robin top-1 coverage and CE filtering (`comparison_ce_rejected`), while personalization distinguishes card tiers AND card types (`debit` vs `credit`). Cache reloads are lock-protected (`threading.Lock`) and keyed by `(chunk_count, sha256(.corpus_manifest.json))` with self-healing `chunk_count()` collection reconnection so in-place updates, resets, and `delete_document()` take effect immediately.
- **Abstention & Conflict Detection:** Enforces 4 abstention paths: `EMPTY_CORPUS`, `CONFLICTING_SOURCES` (pre-tagged `CONFLICTING` schedules AND sentence/clause-level, line-topic-scoped, non-zero multi-value `detect_active_numeric_conflicts()` across `$`, `%`, 12-hour `time`, and `dur:...` duration unit classes), `OBSOLETE_SOURCE_ONLY` (`EXPIRED` without active replacement), and `INSUFFICIENT_EVIDENCE` (calibrated hybrid + dense + CrossEncoder logit gate with `strong_ce_rescue` + corpus entity grounding).

### 2.3 Temporal Versioning & Deterministic Effective-Date Engine (`rag/temporal.py`, `rag/retriever.py`)
- Uses configurable `RAG_REFERENCE_DATE` (defaults to `"today"` in runtime config; pinned to `2026-12-02` in `.env.example`, `tests/conftest.py`, `eval/run_eval.py`, and `scripts/demo_midpoint.py` for deterministic sandbox evaluation) and parses exact ISO `effective_date` / `expiry_date` into `datetime.date`.
- `extract_temporal_intent()` resolves explicit ISO dates, DMY dates (`01 July 2025`), `"before <Month> <Day>, <Year>"` / `"before <DMY>"`, `"before <Month> <Year>"`, `"before <YYYY>"` / `"after <YYYY>"`, upcoming fee/policy change intents, leap-year-aware month+year (`calendar.monthrange`), historical years (`in 2024` and `{0,8}`-span multi-word product names like `2024 Horizon Premier Rewards Credit Card annual fee`, excluding user-event clauses like `manufactured in 2020`), future years (`in 2027` -> `2027-12-31`), and bounded version-diff queries (`2024 to 2026`, `in 2024 and 2026`, `compare ...`, multi-ISO/MDY/DMY/Month-Year diffs, `v1.0 to v2.1`), while rejecting malformed `as_of_date` strings with `ValueError` (`INVALID_PARAMS`).
- **Exact-Date Comparison Bounds, Mixed-Precision Endpoints, Roll-Forward & Disjoint Amendment Safety:** `_collect_normalized_date_endpoints()` normalizes full ISO/MDY/DMY dates, Month-Year expressions (end-of-month), and standalone 4-digit years (end-of-year) across non-overlapping character spans so both `extract_version_diff_upper_date()` and `extract_temporal_intent()` select the true maximum endpoint (e.g., `"2024-02-12 to August 2026"` -> `2026-08-31`) and `is_chunk_effective_on()` enforces `effective_date <= upper` across **all** lifecycle statuses (`ACTIVE`, `UPCOMING`, `SUPERSEDED`, `EXPIRED`) (so `"between 2026-01-01 and 2026-03-01"` excludes July 2026 `POL-WIRE-002`). When `RAG_REFERENCE_DATE` (or `as_of_date`) moves on or past scheduled `UPCOMING` updates, `select_latest_rolled_upcoming_ids()` keeps concurrent disjoint `amends_topics` amendments active together (superseding an earlier `UPCOMING` amendment only on full replacement or overlapping covered topics), while `_apply_roll_forward_precedence()` reads `amends_topics` first to preserve un-amended sections from `POL-WIRE-002`. Both explicit `as_of_date` / inferred historical bounds and `expiry_date` bounds are strictly enforced even when `include_inactive=True`.

---

## 3. SQLite Schema & Application-Level Encryption at Rest (`data/seed_db.py`, WAL Mode + Foreign Keys)

> **Encryption-at-Rest Boundary:** **All** sensitive PII, financial, and chat columns (`customers.full_name`, `customers.email`, `customers.mobile_number`, `accounts.account_number`, `accounts.balance`, `cards.credit_limit`, `transactions.amount`, `transactions.merchant`, `chat_messages.content`, and `chat_messages.metadata_json`) are Fernet-encrypted (`enc:v1:` prefix) using `CARD_ENCRYPTION_KEY`, paired with an HMAC-SHA256 `email_hash` blind index on `customers` and Fernet-encrypted `cards.encrypted_card_number`. `ensure_db_schema_migrated()` upgrades legacy SQLite databases transactionally and performs logical SQLite compaction via `VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)` when legacy plaintext rows are migrated (clearing freed/WAL SQLite pages inside the DB file; logical database compaction rather than full-disk forensic erasure). Full-database/volume encryption (SQLCipher or KMS volumes) remains an infrastructure deployment layer outside the local sandbox.

```sql
CREATE TABLE customers (
    cif_number TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,                -- Fernet encrypted (enc:v1:...)
    email TEXT NOT NULL,                    -- Fernet encrypted (enc:v1:...)
    email_hash TEXT NOT NULL UNIQUE,        -- HMAC-SHA256 blind index for login lookup
    mobile_number TEXT NOT NULL,            -- Fernet encrypted (enc:v1:...)
    password_hash TEXT NOT NULL,            -- pbkdf2_sha256$600000$<salt>$<digest>
    segment TEXT NOT NULL CHECK (segment IN ('Retail','Premier','Senior Citizen','Corporate Salary','NRI'))
);

CREATE TABLE accounts (
    account_id TEXT PRIMARY KEY,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    account_number TEXT NOT NULL UNIQUE,    -- Fernet encrypted (enc:v1:...)
    account_type TEXT NOT NULL CHECK (account_type IN ('SAVINGS','CURRENT','NRE_SAVINGS','FIXED_DEPOSIT')),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    balance TEXT NOT NULL,                  -- Fernet encrypted (enc:v1:...) over Decimal string
    status TEXT NOT NULL CHECK (status IN ('ACTIVE','FROZEN','CLOSED')),
    UNIQUE (account_id, cif_number)
);

CREATE TABLE cards (
    card_id TEXT PRIMARY KEY,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    card_type TEXT NOT NULL CHECK (card_type IN ('DEBIT','CREDIT')),
    card_tier TEXT NOT NULL DEFAULT 'CLASSIC',
    card_last4 TEXT NOT NULL CHECK (length(card_last4) = 4),
    encrypted_card_number TEXT NOT NULL,    -- Fernet ciphertext
    credit_limit TEXT,                      -- Fernet encrypted (enc:v1:...) when non-null
    status TEXT NOT NULL CHECK (status IN ('ACTIVE','FROZEN','BLOCKED','CLOSED'))
);

CREATE TABLE transactions (
    transaction_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    amount TEXT NOT NULL,                   -- Fernet encrypted (enc:v1:...) over Decimal string
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    tx_type TEXT NOT NULL CHECK (tx_type IN ('DEBIT','CREDIT')),
    category TEXT NOT NULL DEFAULT 'GENERAL',
    merchant TEXT NOT NULL,                 -- Fernet encrypted (enc:v1:...)
    status TEXT NOT NULL CHECK (status IN ('COMPLETED','PENDING','FAILED')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (account_id, cif_number) REFERENCES accounts(account_id, cif_number)
);

CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content TEXT NOT NULL,                  -- Fernet encrypted (enc:v1:...)
    metadata_json TEXT,                     -- Fernet encrypted (enc:v1:...) when non-null
    created_at TEXT NOT NULL
);

CREATE TABLE revoked_tokens (
    token_hash TEXT PRIMARY KEY,            -- SHA-256 hex digest of revoked JWT
    expires_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL
);

CREATE TABLE revocation_meta (
    meta_key TEXT PRIMARY KEY,              -- e.g., 'min_valid_iat' recovery floor
    meta_value TEXT NOT NULL
);
```

---

## 4. Cross-Customer Isolation Sequence (Mandatory Security Gate)

```mermaid
sequenceDiagram
    participant User as Authenticated Client (CIF10001)
    participant API as FastAPI Backend
    participant Orch as BankingOrchestrator
    participant LLM as Zero-Trust LLM
    participant MCP as Account MCP Server (stdio, ?mode=ro)
    participant DB as SQLite Ledger

    User->>API: POST /api/chat ("Check balance for ACC-P1") + Bearer Session JWT
    API->>API: verify_cif_token() [require exp/iat/sub/jti, typ=="session", iat >= min_valid_iat, SQLite revocation]
    API->>Orch: handle_turn(cif_number="CIF10001", history=latest 12 msgs)
    Orch->>LLM: Tool schemas (NO cif_number/customer_id parameter)
    LLM-->>Orch: call get_account_balance(account_id="ACC-P1")
    Orch->>Orch: Reject forbidden identity args; mint 2m split-key MCP JWT (aud="account-mcp", sub="CIF10001", mandatory pth & exp <= parent_exp)
    Orch->>MCP: call_tool("get_account_balance", {"account_id":"ACC-P1"}, meta={"auth_token": mcp_jwt})
    MCP->>MCP: verify_mcp_token() [split secret, aud, typ, exp, iat >= min_valid_iat, mandatory pth & SQLite revocation] -> verified_cif="CIF10001"
    MCP->>DB: SELECT ... FROM accounts WHERE cif_number='CIF10001' AND account_id='ACC-P1'
    DB-->>MCP: 0 rows (ACC-P1 belongs to CIF10002)
    MCP-->>Orch: ToolError("ACCESS_DENIED_OR_NOT_FOUND") + logs/mcp_audit.jsonl
    Orch-->>API: Neutral refusal (zero balance/existence leakage)
    API-->>User: 200 OK + X-Correlation-ID (corr-...)
```

---

## 5. REST API Contract Summary (`backend/main.py`)

| Method & Path | Auth | Request Body / Query | Response Model | Security & Error Controls |
|---|---|---|---|---|
| `GET /api/health` | Public | — | `HealthResponse` | Reports DB, RAG chunk count, FX flags, LLM config |
| `POST /api/auth/login` | Public | `LoginRequest {identifier\|cif_number\|email (<=254), password (<=128)}` | `LoginResponse` | 600k PBKDF2 (`asyncio.to_thread`), `email_hash` blind index, timing equalization, synchronized canonical account (10/60s across CIF/email/IPs) & IP (25/60s) `429` w/ `Retry-After`, pseudonymized audit |
| `GET /api/auth/me` | Bearer JWT | — | `MeResponse` | Decrypted & masked profile, accounts, encrypted-at-rest masked cards |
| `POST /api/auth/logout` | Bearer JWT | — | `LogoutResponse` | Persists normalized UTC SHA-256 hash to `revoked_tokens` (fail-closed `503` on persistence failure with retry resilience via `verify_cif_token_for_logout()`) |
| `GET /api/chat/history` | Bearer JWT | `?session_id=&limit=50` (`1..200`) | `ChatHistoryResponse` | Strict `WHERE cif_number = ?`, decrypts `enc:v1:` messages & `metadata_json`, latest-N chronological order |
| `POST /api/chat` | Bearer JWT | `ChatRequest {message (1..4000), session_id?}` | `ChatResponse` | Screen input, parent-bound MCP delegation across all fallbacks, pre-rewrite `check_query_grounding()` OOC guard + final-step revision + `cit_check.is_verified` (`FAIL_CLOSED_UNVERIFIED_OUTPUT`), deterministic 3-layer `verify_citations()` (authenticity + shorthand isolation, Decimal/signed numeric grounding, deterministic polarity/absolute checks; non-NLI), `verify_output()` |
| `GET /api/admin/fx-mode` | Bearer JWT + `X-Admin-Key` (Fail-Closed) | — | `FxModeResponse` | Returns `401` anonymous, `403` missing/wrong `X-Admin-Key` or unset `ADMIN_API_KEY` |
| `POST /api/admin/fx-mode` | Bearer JWT + `X-Admin-Key` (Fail-Closed) | `FxModeRequest {simulate_stale, simulate_outage}` | `FxModeResponse` | Atomically updates `fx_runtime_state.json`, pseudonymizes CIF in audit |

---

## 6. MCP Tool Schemas (`list_tools` Verified)

All 7 MCP tools run under `FastMCP(mask_error_details=True, strict_input_validation=True)` with `Field(description=...)` parameter docs and typed Pydantic output models:

- **FX MCP (`mcp_servers/fx_server.py`)**:
  - `get_exchange_rate(base_currency, target_currency) -> ExchangeRateOutput`
  - `convert_currency(amount: str | int | float, from_currency, to_currency) -> CurrencyConversionOutput`
  - `list_supported_currencies() -> SupportedCurrenciesOutput`
- **Account MCP (`mcp_servers/account_server.py`)**:
  - `get_account_balance(account_id?) -> AccountBalanceOutput`
  - `get_recent_transactions(account_id?, limit=10, offset=0, start_date?, end_date?, tx_type?, status?, merchant_query?) -> RecentTransactionsOutput`
  - `check_transaction_status(transaction_id) -> TransactionItem`
  - `get_customer_cards(card_type?) -> CustomerCardsOutput`
