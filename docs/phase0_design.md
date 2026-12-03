# Architecture, Technical Design & Contracts — Phases 1 & 2

**Project:** Horizon Sandbox Bank — Intelligent Conversational Banking Assistant  
**Updated:** 2026-12-03 (Synchronized with Round 7 post-remediation Phases 1 & 2 implementation)

---

## 1. Layered Module Architecture (Zero Circular Coupling)

```
shared/                         # Low-level core (no imports from backend/rag/mcp_servers)
├── config.py                   # Validated pydantic-settings, distinct split JWT keys, RAG/FX/MCP tunables
├── security.py                 # Lazy Fernet, 600k PBKDF2, strict HS256 JWT, SQLite revocation, safe masking, mcp_audit JSONL
└── fx_state.py                 # PID+UUID atomic runtime FX stale/outage override store

data/                           # Synthetic SQLite ledger & multi-format public policy corpus
├── seed_db.py                  # 6 CIFs, 8 accounts (incl. FROZEN), 8 encrypted cards, 36 txns, revoked_tokens, WAL
├── generate_sample_pdf.py      # Generates 7 multi-page banking PDF brochures with headers/footers
└── corpus/                     # 27 files: 18 .md, 1 .html (with <table>), 1 .txt, 7 .pdf (71 token-bounded chunks)

rag/                            # Phase 1 — Hybrid Neural-Reranked Temporal RAG Pipeline
├── ingest.py                   # YAML/HTML-table/PDF/TXT parsers, CHUNKER_VERSION="v2.3", hard <=240-token cap, per-chunk SHA-256 & source_path sync
├── bm25.py                     # Pure-Python BM25Okapi inverted index with stemming, banking synonyms & coverage
├── temporal.py                 # Temporal intent extraction (ISO, DMY, before/after, user-year skip, multi-ISO diffs) & effective-date lifecycle
├── grounding.py                # Corpus-driven OOC entity grounding & clause-level topic-scoped active numeric conflict detector
└── retriever.py                # Chroma HNSW collection.query() + BM25 + RRF + CrossEncoder reranker & partial-amendment roll-forward

mcp_servers/                    # Phase 2 — Isolated FastMCP 4 JSON-RPC stdio Servers
├── fx_server.py                # Live ECB/Frankfurter API + TTL cache + fallback, pre-rounding Decimal ISO-4217, 1:1 identity attribution, 3 tools
└── account_server.py           # Strict ?mode=ro SQLite, split-key MCP JWT + revocation verify, max_length-bounded 4 read-only tools

backend/                        # FastAPI Boundary & Agent Orchestration
├── main.py                     # Modular route groups (health/admin, auth, chat), async background lifespan Embedder+CrossEncoder pre-warm, rate limits
├── orchestrator.py             # Dynamic tool-server routing, partial-discovery recovery, _ToolCallOutcome, pre-citation thought stripping, 1-turn revision
├── deterministic_fallback.py   # Modular real-tool composite multi-tool fallback engine (asyncio.to_thread RAG incl. companion FX policy + sanitized errors)
├── mcp_client.py               # FastMCP 4 stdio _PersistentServerWorker (asyncio.timeout close & done guard), fail-fast recycle, domain-first error codes
├── guardrails.py               # Input screening, XML wrappers, strip_model_thoughts(), strict citation/shorthand/lowercase & 12h+ISO-UTC numeric verify_citations()
├── db.py                       # WAL SQLite queries (status != 'CLOSED'), constant-time login, latest-N chat history, session rollback helpers
├── schemas.py                  # Pydantic v2 REST request/response contracts
└── audit.py                    # Masked JSONL API audit logger (logs/audit.jsonl)

eval/ & scripts/                # Evaluation & Standalone Midpoint Demonstration
├── eval/rag_eval_dataset.json  # 65 labeled queries (policy, accounts, loans, cards, colloquial, temporal, comparison, OOC)
├── eval/run_eval.py            # Clean-clone auto-seed/ingest, Recall@5/Hit@1/MRR/NDCG@5/Precision@k + 15-case Stratified Live-LLM Benchmark (deterministic FX)
└── scripts/demo_midpoint.py    # Backend-only CLI walkthrough verifying /api/auth/me + 16 live turns, saving docs/midpoint_demo_transcript.md
```

---

## 2. Phase 1 RAG Design Rationale

### 2.1 Multi-Format Ingestion & Token-Aware Chunking (`rag/ingest.py`)
- **Formats:** `.md` (PyYAML `yaml.safe_load` frontmatter, `##` & `###` section paths), `.html`/`.htm` (BeautifulSoup stripping `script/style/nav/footer`, preserving `h1..h6`/non-`<section>` blocks and lowercase `<meta>` tags, deduplicating nested `<section>` tags, converting `<table>` into atomic pipe-delimited rows, and preserving `<dl>`/`<div>`/`<p>`/`<li>`), `.txt` (strict `document_id` / multi-key header threshold + paragraph/section split), and `.pdf` (`pypdf` with generic repeated running header/footer removal, generic ALL-CAPS & numbered multi-section-per-page splitting, and expanded compound-prefix-safe soft-hyphen unwrapping), discovered recursively via `rglob("*")`.
- **Token Budget (`<= 240` tokens incl. contextual header):** `all-MiniLM-L6-v2` silently truncates inputs exceeding `256` WordPiece tokens. `_chunk_section_text_tokens()` measures exact tokenizer length of `header_prefix + body` and splits strictly on sentence/bullet boundaries (`max_tokens=200`, `overlap_tokens=30` with tail-overlap fallback). Verified invariant across all **71** chunks: **`max_tokens = 224 <= 256` (zero truncated chunks)**.
- **Honest Page Metadata & Versioned IDs:** PDF chunks store real 1-based page numbers (`page >= 1`); pageless `.md`/`.html`/`.txt` chunks store `page = 0` in Chroma and expose `page = None` in `RetrievedChunk` / `CitationItem`. Chunk IDs include document version (`{doc_id}__v{version}__c{idx:02d}`) so multiple versions can coexist cleanly under a single `document_id`.
- **Idempotent Incremental Sync & Lifecycle:** Each chunk stores per-chunk SHA-256 `content_hash`, `source_path`, `ingested_at`, `expiry_date`, `chunk_index`, and `total_chunks`. `ingest_corpus(reset=False)` deletes orphaned chunks and upserts only modified documents (auto-resetting on chunker or model drift); `needs_reingest()` checks `.corpus_manifest.json` against live corpus file hashes, **`CHUNKER_VERSION = "v2.3"`**, and **`embedding_model`**; `delete_document()` deletes by `document_id` and cleans both `source_path` and `source` keys (with legacy basename fallback for nested subdirectories) in the manifest; `reset=True` and incremental cleanup remove orphaned HNSW UUID directories on disk (verified single UUID directory).

### 2.2 Hybrid Retrieval & Neural Reranking (`Chroma HNSW` + `BM25Okapi` + `RRF` + `CrossEncoder`) (`rag/bm25.py`, `rag/grounding.py`, `rag/retriever.py`)
- **Why True Hybrid + Cross-Encoder Reranking:** Dense-only top-k misses exact policy IDs (`POL-WIRE-002`) and shorthand (`CD`, `NRE`). Real ChromaDB HNSW vector search (`collection.query()`) runs alongside our pure-Python `BM25Index`, candidates are fused via Reciprocal Rank Fusion (`RRF_k = 60`), and the top-8 active candidates are reranked locally by `cross-encoder/ms-marco-MiniLM-L-6-v2` (`rag_reranker_min_logit = -3.5`, with exact multi-token BM25 phrase rescue), while un-reranked rank-9+ candidates receive calibrated tail scores and active-vs-inactive comparisons use apples-to-apples pre-rerank `hybrid_score` + `dense_score >= 0.50` and `bm25_score >= 0.30` floors on expired-only abstention.
- **Coverage-Weighted Scoring & Corpus-Driven OOC Grounding (`rag/grounding.py`):** Raw BM25 is weighted by query-term coverage (`0.25 + 0.75 * coverage`) using raw and stemmed synonym lookups, while `check_corpus_entity_grounding()` strips negative `"does not include"` / `"not available for"` clauses and dynamically checks external proper nouns (with relationship, holiday, 3-token dispute-merchant, travel-query, and sovereign `_ISO_COUNTRY_NAMES` wire exemptions), `<modifier> <banking_head_noun>` / attribute-noun phrases (clause-scoped across commas, catching `IRA CD`, `business checking`, `Horizon Business Savings Account`, `Debit Card APR`, `staking`), lowercase fintech/crypto user-action inquiries (`_USER_ACTION_FEATURE_RE` with `.isdigit()` guard), and comparison queries (`use_reranker=True`) directly against the indexed corpus vocabulary.
- **Comparison, Personalization & Thread-Safe Cache:** Multi-product comparisons dynamically match corpus `product_name` values + aliases with round-robin top-1 coverage and CE filtering (`comparison_ce_rejected`), while personalization distinguishes card tiers AND card types (`debit` vs `credit`). Cache reloads are lock-protected (`threading.Lock`) and keyed by `(chunk_count, sha256(.corpus_manifest.json))` with self-healing `chunk_count()` collection reconnection so in-place updates, resets, and `delete_document()` take effect immediately.
- **Abstention & Conflict Detection:** Enforces 4 abstention paths: `EMPTY_CORPUS`, `CONFLICTING_SOURCES` (pre-tagged `CONFLICTING` schedules AND sentence/clause-level, line-topic-scoped, non-zero multi-value `detect_active_numeric_conflicts()` across active docs), `OBSOLETE_SOURCE_ONLY` (`EXPIRED` without active replacement), and `INSUFFICIENT_EVIDENCE` (calibrated hybrid + dense + CrossEncoder logit gate + corpus entity grounding).

### 2.3 Temporal Versioning & Deterministic Effective-Date Engine (`rag/temporal.py`, `rag/retriever.py`)
- Uses configurable `RAG_REFERENCE_DATE` (defaults to `2026-12-02` for deterministic sandbox evaluation; set `"today"` for wall-clock production dates) and parses exact ISO `effective_date` / `expiry_date` into `datetime.date`.
- `extract_temporal_intent()` resolves explicit ISO dates, DMY dates (`01 July 2025`), `"before <Month> <Day>, <Year>"` / `"before <DMY>"`, `"before <Month> <Year>"`, `"before <YYYY>"` / `"after <YYYY>"`, upcoming fee/policy change intents, leap-year-aware month+year (`calendar.monthrange`), historical years (`in 2024` and `{0,8}`-span multi-word product names like `2024 Horizon Premier Rewards Credit Card annual fee`, excluding user-event clauses like `manufactured in 2020`), future years (`in 2027` -> `2027-12-31`), and bounded version-diff queries (`2024 to 2026`, `in 2024 and 2026`, `compare ...`, multi-ISO-date comparisons, `v1.0 to v2.1`), while rejecting malformed `as_of_date` strings with `ValueError` (`INVALID_PARAMS`).
- **True Effective-Date Roll-Forward & Partial-Amendment Safety:** When `RAG_REFERENCE_DATE` (or `as_of_date`) moves on or past a scheduled `UPCOMING` policy's `effective_date` (e.g., `RAG_REFERENCE_DATE=2027-02-01` or historical `2027-01-15`), `POL-WIRE-003` (`2027-01-01`) automatically promotes to active policy (tie-breaking multiple `UPCOMING` schedules by latest `effective_date`) while preserving un-amended sections from `POL-WIRE-002` (such as `incoming`, `recall`, `cancellation`, `investigation`, `limit` queries). Both explicit `as_of_date` / inferred historical bounds and `expiry_date` bounds are strictly enforced even when `include_inactive=True`.

---

## 3. SQLite Schema (`data/seed_db.py`, WAL Mode + Foreign Keys)

```sql
CREATE TABLE customers (
    cif_number TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    mobile_number TEXT NOT NULL,
    password_hash TEXT NOT NULL,            -- pbkdf2_sha256$600000$<salt>$<digest>
    segment TEXT NOT NULL CHECK (segment IN ('Retail','Premier','Senior Citizen','Corporate Salary','NRI'))
);

CREATE TABLE accounts (
    account_id TEXT PRIMARY KEY,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    account_number TEXT NOT NULL UNIQUE,
    account_type TEXT NOT NULL CHECK (account_type IN ('SAVINGS','CURRENT','NRE_SAVINGS','FIXED_DEPOSIT')),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    balance TEXT NOT NULL,                  -- Exact Decimal TEXT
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
    credit_limit TEXT,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE','FROZEN','BLOCKED','CLOSED'))
);

CREATE TABLE transactions (
    transaction_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    amount TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    tx_type TEXT NOT NULL CHECK (tx_type IN ('DEBIT','CREDIT')),
    category TEXT NOT NULL DEFAULT 'GENERAL',
    merchant TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('COMPLETED','PENDING','FAILED')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (account_id, cif_number) REFERENCES accounts(account_id, cif_number)
);

CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cif_number TEXT NOT NULL REFERENCES customers(cif_number),
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE revoked_tokens (
    token_hash TEXT PRIMARY KEY,            -- SHA-256 hex digest of revoked JWT
    expires_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL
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
    API->>API: verify_cif_token() [require exp/iat/sub/jti, typ=="session", SQLite revocation]
    API->>Orch: handle_turn(cif_number="CIF10001", history=latest 12 msgs)
    Orch->>LLM: Tool schemas (NO cif_number/customer_id parameter)
    LLM-->>Orch: call get_account_balance(account_id="ACC-P1")
    Orch->>Orch: Reject forbidden identity args; mint 2m split-key MCP JWT (aud="account-mcp", sub="CIF10001")
    Orch->>MCP: call_tool("get_account_balance", {"account_id":"ACC-P1"}, meta={"auth_token": mcp_jwt})
    MCP->>MCP: verify_mcp_token() [split secret, aud, typ, exp, SQLite revocation] -> verified_cif="CIF10001"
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
| `POST /api/auth/login` | Public | `LoginRequest {identifier\|cif_number\|email (<=254), password (<=128)}` | `LoginResponse` | 600k PBKDF2 (`asyncio.to_thread`), timing equalization, `429` after 10/acct or 25/IP failures / 60s |
| `GET /api/auth/me` | Bearer JWT | — | `MeResponse` | Masked profile, accounts, encrypted-at-rest masked cards |
| `POST /api/auth/logout` | Bearer JWT | — | `LogoutResponse` | Persists SHA-256 token hash to `revoked_tokens` (fail-closed read check) |
| `GET /api/chat/history` | Bearer JWT | `?session_id=&limit=50` (`1..200`) | `ChatHistoryResponse` | Strict `WHERE cif_number = ?`, latest-N chronological order |
| `POST /api/chat` | Bearer JWT | `ChatRequest {message (1..4000), session_id?}` | `ChatResponse` | Guardrails, Async Hybrid+CrossEncoder RAG + MCP, 1-turn grounded revision + `FX_OUTAGE_ABSTENTION_ENFORCED`, strict `verify_citations()` (ID+ver+date+sec+page+unit-safe numeric), `verify_output()` |
| `GET /api/admin/fx-mode` | Bearer JWT + `X-Admin-Key` (Fail-Closed) | — | `FxModeResponse` | Returns `401` anonymous, `403` missing/wrong `X-Admin-Key` or unset `ADMIN_API_KEY` |
| `POST /api/admin/fx-mode` | Bearer JWT + `X-Admin-Key` (Fail-Closed) | `FxModeRequest {simulate_stale, simulate_outage}` | `FxModeResponse` | Atomically updates `fx_runtime_state.json`, audits real CIF |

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
