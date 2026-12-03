# Horizon Sandbox Bank — Intelligent Conversational Banking Assistant (Hybrid RAG + FastMCP 4)

> **Educational Sandbox Prototype Only:** Operates over synthetic customer accounts, synthetic test cards (`4000-0000-0000-xxxx`), synthetic banking policies/products, and public read-only ECB exchange rates (with synthetic offline fallback). Zero real customer data, live card numbers, or money-movement operations.

---

## Key Capabilities

- **Zero-Trust Cross-Customer Isolation & Fail-Closed Admin Controls (Mandatory Security Gate: `PASS`):**
  - Users authenticate with CIF number or email (`customers.email_hash` HMAC-SHA256 blind index) + PBKDF2-HMAC-SHA256 (`600,000` iterations run off the event loop via `asyncio.to_thread`, constant-time missing-user timing equalization, **global cross-IP per-account `10/60s`** + **per-IP `25/60s`** brute-force `429` rate limiting) to receive a signed HS256 session JWT (`typ="session"`, required claims `exp/iat/sub/jti`).
  - `/api/admin/fx-mode` is **100% fail-closed**: requires both a valid Bearer session JWT **and** a matching `X-Admin-Key` header against `ADMIN_API_KEY` (returns `401` anonymous, `403` for authenticated non-admin retail callers or when `ADMIN_API_KEY` is unset).
  - `/api/auth/logout` enforces **strict fail-closed token revocation**: `revoke_token()` persists SHA-256 token hashes to SQLite (`revoked_tokens`) and raises `RevocationPersistenceError` -> HTTP `503` if durability fails; `is_token_revoked()` fails closed (`True`) if the revocation DB or `revoked_tokens` table is missing or raises any `sqlite3.Error`.
  - Account MCP tools **never expose `cif_number` or `customer_id`** in their LLM-visible `input_schema` (`strict_input_validation=True`, `additionalProperties: false`).
  - The trusted FastAPI orchestrator mints a short-lived (2-minute) HS256 MCP JWT using a **dedicated / domain-separated signing key** (`aud="account-mcp"`, `typ="mcp_access"`, `sub=cif_number`) and passes it out-of-band via FastMCP 4 `meta={"auth_token", "trace_id"}`.
  - The Account MCP server opens SQLite strictly in **read-only URI mode** (`?mode=ro` + `PRAGMA query_only = ON`), independently verifies DB availability (`ACCOUNT_SERVICE_UNAVAILABLE` if DB file is absent) and then validates the MCP JWT + **fail-closed SQLite-persisted cross-process token revocation**, decrypts encrypted account numbers at read time before masking, enforces `WHERE t.cif_number = ? AND a.cif_number = ?` with escaped `LIKE` wildcards on every SQL query, masks internal DB errors (`mask_error_details=True`), logs all successes/denials/errors to `logs/mcp_audit.jsonl`, and returns a uniform `ACCESS_DENIED_OR_NOT_FOUND` anti-oracle error.
- **Application-Level Encryption at Rest & Clean Structured Auditability:**
  - Application-level Fernet encryption (`CARD_ENCRYPTION_KEY`) protects all sensitive PII/PCI columns stored in SQLite: `customers.full_name`, `customers.email` (paired with an HMAC-SHA256 `email_hash` blind index), `customers.mobile_number`, `accounts.account_number`, `chat_messages.content` (`enc:v1:` prefix with transparent legacy plaintext read fallback), and `cards.encrypted_card_number` (standard Fernet ciphertext; only `card_last4` stored in plaintext). Full-database/volume encryption (e.g., SQLCipher or KMS-encrypted disks) remains a production deployment infrastructure layer outside the local sandbox.
  - Centralized `shared/` layer (`shared/config.py`, `shared/security.py`, `shared/fx_state.py`) enforces startup secret validation (rejects placeholder or `<32`-char JWT / `<16`-char admin keys), sanitizes `X-Correlation-ID`, masks PII/PCI including emails (`EMAIL_PATTERN` -> `[REDACTED_EMAIL]`), redacts failed-login `audit.jsonl` identifiers (`ANONYMOUS` unless `^CIF\d{5}$` + masked `identifier`) without corrupting `correlation_id`/`session_id` or 10+ digit FX amounts, writes per-server MCP stderr logs (`logs/mcp_fx_stderr.log`, `logs/mcp_account_stderr.log`), and writes clean structured JSONL trails to `logs/audit.jsonl` (API) and `logs/mcp_audit.jsonl` (MCP tool calls).
- **Phase 1 — Hybrid Neural-Reranked & Temporally Version-Aware Local RAG (`rag/`):**
  - **27 multi-format corpus documents (`71` token-bounded chunks):** 18 Markdown (`.md`), 1 HTML (`.html` with preserved `<table>` schedules), 1 Plain Text (`.txt`), and **7 multi-page PDFs** (`.pdf` protected by `.gitattributes` `binary`, clean xref byte offsets with zero pypdf recovery warnings, wrapped bullets unwrapped cleanly) covering Public Policies, FAQs, Customer Segments, Accounts, Loans, and Cards — plus `SUPERSEDED`, `EXPIRED`, `UPCOMING` (`2027-01-01`), and `CONFLICTING` documents.
  - **Token-Aware Chunking (`<= 240` tokens incl. contextual header):** Hard-capped strictly under `all-MiniLM-L6-v2`'s `256`-token ceiling with capped headers (`<= 80` tokens) and binary-searched character slicing for unbroken tokens (`max=224` tokens, zero truncation warnings), strict malformed-YAML `ValueError` rejection, HTML `h1..h6`/non-`<section>`/lowercase `<meta>` preservation & nested `<section>` deduplication, strict `.txt` header detection, `rglob("*")` corpus discovery, row-aware oversized table splitting, generic ALL-CAPS PDF heading detection, real 1-based page numbers for PDFs (`null` for pageless MD/HTML/TXT), metadata-inclusive chunk `content_hash` + `amends_topics` + `source_path` metadata + `CHUNKER_VERSION = "v2.4"` + `embedding_model` drift detection (`needs_reingest()`, nested-subdirectory-safe `delete_document()` with manifest updates), `Path.resolve()` Chroma release, and unconditional HNSW orphan cleanup on both `reset=True` and `reset=False`.
  - **True Hybrid + Neural Reranking (`Chroma HNSW` + `BM25Okapi` + `RRF` + `CrossEncoder`):** Real ChromaDB `collection.query()` dense vector search + pure-Python `BM25Index` (stemming + banking synonym expansion incl. dispute acknowledgment/written synonyms + query-term coverage) fused via Reciprocal Rank Fusion (`RRF_k = 60`) and reranked locally by `cross-encoder/ms-marco-MiniLM-L-6-v2` with calibrated tail scoring, guarded `strong_ce_rescue`, and apples-to-apples `hybrid_score` active-vs-inactive comparison. Thread-safe manifest-keyed cache invalidation + self-healing collection reconnect, corpus-driven vocabulary & entity grounding (zero eval-hardcoded brand lists; negative `"does not include"` / `"not available for"` clause stripping; lowercase fintech/crypto user-action inquiry checks; travel-gated & sovereign-country wire location exemptions; relationship/holiday/multi-word-dispute exemptions; `IRA CD` / `Debit Card APR` / comparison OOC guards), line-topic- & tier-scoped multi-value `detect_active_numeric_conflicts()` (`$`, `%`, 12-hour `time`, and `dur:...` durations), and deterministic `RAG_REFERENCE_DATE` (`2026-12-02` or `"today"`) effective-date engine supporting point-in-time `as_of_date` resolution, **automatic future effective-date roll-forward** using `amends_topics` metadata before keyword fallback, and exact-date bounded version diffs (`extract_version_diff_upper_date()` enforced across all lifecycle statuses, plus multi-date MDY/DMY/Month-Year diffs).
  - **Programmatic Grounding & Hard Abstention:** Live LLM turns run RAG off the event loop (`asyncio.to_thread`), validate `include_inactive` strictly (`_parse_bool_arg`) and inspect `retrieve()` signatures via `inspect.signature`, programmatically retry category-filtered RAG abstentions once unscoped on the original `user_message` while locking step-0 OOC abstentions against LLM query-rewrite bypasses, strip leaked `<thought>`/`<think>` reasoning tags via `strip_model_thoughts()` pre-citation (and in `verify_output()` defense-in-depth, zero thought leaks), enforce `HARD_ABSTENTION_ENFORCED` / `FX_OUTAGE_ABSTENTION_ENFORCED` while preserving partial composite success, guard against skip-RAG and post-RAG hallucination with a 1-turn grounded revision, and run `verify_citations()` to validate `(document_id, version, effective_date, word-aligned >=4-char section, page)`, strip fabricated tags, and enforce **currency-aware** (`$` for USD, `EUR:`/`GBP:`/`AED:`/`JPY:`/etc. for non-USD, dual symbol+ISO forms, currency-grouped deltas), **duration-aware** (`dur:...`, `calendar_day`->`day`, standard equivalences), **12h + ISO-UTC time**, and **clause/tier-scoped** numeric grounding across both RAG chunks and structured JSON MCP outputs (`UNVERIFIED_NUMERIC_CLAIM`).
- **Phase 2 — Two Hardened FastMCP 4 `stdio` Tool Servers (`mcp_servers/`):**
  1. `mcp_servers/fx_server.py` (3 typed tools): Live **ECB / Frankfurter API** rates (`httpx`, 3s timeout, strict finite `> 0` upstream rate validation, observation-date freshness check `<= MAX_FX_OBSERVATION_AGE_DAYS = 5`) with in-memory TTL cache, honest per-currency & 1:1 identity source attribution (`PEGGED_CURRENCIES = frozenset({"AED"})`; missing non-pegged currencies like `EUR`/`GBP`/`JPY` fall back to stale `FX_OFFLINE_FALLBACK_SOURCE` and are never cached fresh), warm stale-while-error and cold-cache uncached stale offline fallback, full-precision `Decimal` (`ROUND_HALF_UP`) conversion without intermediate 6dp drift, ISO-4217 minor units (`JPY: 0dp`, others `2dp`), strict pre-rounding sub-minor-unit amount rejection, and `list_supported_currencies`.
  2. `mcp_servers/account_server.py` (4 typed read-only tools): `get_account_balance` (`ACTIVE`/`FROZEN`, `SAVINGS`/`CURRENT`/`NRE_SAVINGS`/`FIXED_DEPOSIT`, consistent `status != 'CLOSED'` across API & MCP), filtered & paginated `get_recent_transactions` (`1 <= limit <= 50`, `0 <= offset <= 500` in JSON Schema, escaped `LIKE` `merchant_query`), `check_transaction_status`, and masked `get_customer_cards` (`ACTIVE`/`FROZEN`/`BLOCKED`/`CLOSED`).
- **Resilient OpenAI-Compatible Orchestrator (`backend/orchestrator.py` + `backend/deterministic_fallback.py`):**
  - Dynamic `tool_name -> server` routing populated from MCP `list_tools()` with partial-failure retry resilience, dedicated single-task `_PersistentServerWorker` per MCP server (strict AnyIO cancel-scope ownership, fail-fast timeout recycle, bounded close timeout & done-task guard, prefix-anchored domain error classification before Pydantic validation fallback), concurrent parallel tool execution via `asyncio.gather()`, `_ToolCallOutcome` & clean non-JSON `MAX_STEPS_SYNTHESIZED` summaries, loop-safe `AsyncOpenAI` pooling (`max_retries=0` for immediate primary→fallback failover: `gemini-3.5-flash-lite` → `gemma-4-31b-it`), Gemini `thought_signature` preservation, explicit malformed-JSON recovery, latest-N chronological multi-turn history (`ORDER BY id DESC LIMIT ?`), and a decoupled composite multi-tool deterministic fallback (including strict `requested_type` matching that never silently substitutes a savings account when checking/current is absent).

---

## Architecture & Trust Boundaries

```mermaid
flowchart TB
    CLI["CLI Midpoint Demo\nscripts/demo_midpoint.py"]
    UI["React + Vite Portal\nfrontend/ (Phase 4, Optional)"]
    SHARED["shared/\nValidated Config · Lazy Fernet · 600k PBKDF2\nSplit JWT + SQLite Revocation · FX State"]
    API["FastAPI Backend (backend/main.py)\nSession JWT · Per-IP/Acct Rate Limit · Fail-Closed /api/admin/fx-mode\nGlobal CORS-Safe Error Handler · Masked audit.jsonl"]
    ORCH["Agent Orchestrator (backend/orchestrator.py)\nDiscovered Tool Routing · Parallel Calls · Async RAG\nHard Abstention · Citation + Numeric verify_citations()"]
    LLM["Primary / Fallback / Local LLM (Zero Trust)"]
    RAG["Hybrid Neural-Reranked Temporal RAG (rag/)\nChroma HNSW + BM25Okapi + RRF + CrossEncoder\nCorpus Entity Grounding · as_of_date · Conflict Detection"]
    FX["FastMCP 4 stdio: fx_server.py\nLive ECB/Frankfurter + Cache + Fallback\nDecimal ISO-4217 · 3 Typed Tools"]
    ACCT["FastMCP 4 stdio: account_server.py\nStrict ?mode=ro SQLite · Verifies Split-Key MCP JWT\nCross-Process Revocation · 4 Typed Tools"]
    DB["SQLite WAL: data/banking_sandbox.db\n6 CIFs · 8 Accts (incl. FROZEN) · 8 Encrypted Cards\n36 Txns · Latest-N Chat History · revoked_tokens"]

    CLI -->|"Bearer Session JWT"| API
    UI -->|"Bearer Session JWT"| API
    API --> ORCH
    ORCH -->|"Dynamic Schemas (NO cif_number)\nXML-Escaped Untrusted Data"| LLM
    ORCH -->|"Hybrid + Temporal Search"| RAG
    ORCH -->|"stdio + timeout + reconnect"| FX
    ORCH -->|"stdio + meta.auth_token (2m Split-Key JWT)"| ACCT
    ACCT -->|"read-only URI"| DB
    API --> DB
    API -.-> SHARED
    RAG -.-> SHARED
    FX -.-> SHARED
    ACCT -.-> SHARED
```

For complete architecture rationale, SQLite DDL, REST contracts, MCP JSON schemas, and threat model, see [docs/phase0_design.md](docs/phase0_design.md).

---

## Quick Start (<= 15 Minutes)

### Prerequisites
- Python **3.11+** (tested on Python 3.14.3)
- *(Optional, only for Phase 4 React UI)* Node.js **20+** & `npm`

### 1. Install Dependencies
```powershell
cd banking-assistant
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Automatic Fresh-Clone Bootstrap & Launch
`run_local.py` (as well as `eval/run_eval.py` and `scripts/demo_midpoint.py`) automatically creates `.env` from `.env.example` on fresh clones with freshly generated random 64-char hex `JWT_SECRET`, `MCP_JWT_SECRET`, `ADMIN_API_KEY`, and a valid Fernet `CARD_ENCRYPTION_KEY`, seeds SQLite if absent, and syncs ChromaDB whenever corpus hashes change. `pytest -v` also runs directly on clean clones with ephemeral in-memory keys and full temp-dir isolation (SQLite, ChromaDB, audit logs, and MCP stderr):

```powershell
# Backend-only mode (Phases 1 & 2 — zero Node.js/npm required!)
python run_local.py --backend-only

# Or run the standalone CLI Midpoint Walkthrough directly (no UI required):
python scripts/demo_midpoint.py

# Or launch full stack (FastAPI backend + Phase 4 React UI):
python run_local.py        # Windows PowerShell: .\start.ps1 | Linux/macOS: ./start.sh
```
- **Backend API & OpenAPI Docs:** `http://127.0.0.1:8000` (`/api/health`, `/docs`)
- **Frontend UI (when not `--backend-only`):** `http://127.0.0.1:5173`

*(To enable Live LLM mode instead of deterministic fallback, set `LLM_API_KEY` and `LLM_FALLBACK_API_KEY` in `.env`, or uncomment the local Ollama profile in `.env.example`.)*

---

## Synthetic Sandbox Demo Accounts

All 6 demo accounts share password **`demo123`** (36 transactions seeded across 90 days):

| CIF Number | Name | Email | Segment | Seeded Accounts (Masked) | Tiered Cards (Encrypted at Rest) |
|---|---|---|---|---|---|
| `CIF10001` | Aarav Menon | `aarav@sandbox.bank` | Retail | `ACC-A1` (`ACCT-****-8842`, SAVINGS, `$5,420.75`, `ACTIVE`), `ACC-A2` (`ACCT-****-9910`, CURRENT, `$1,820.00`, `ACTIVE`) | `CRD-101` (`CASHBACK CREDIT`, `•••• 4242`) |
| `CIF10002` | Priya Nair | `priya@sandbox.bank` | Premier | `ACC-P1` (`ACCT-****-4419`, SAVINGS, `$19,850.40`, `ACTIVE`), `ACC-P2` (`ACCT-****-4499`, CURRENT, `$1,250.00`, `FROZEN`) | `CRD-201` (`PREMIER CREDIT`, `•••• 8811`), `CRD-202` (`PLATINUM DEBIT`, `•••• 7721`) |
| `CIF10003` | Rohan Verma | `rohan@sandbox.bank` | Retail | `ACC-R1` (`ACCT-****-7731`, CURRENT, `€3,100.25`, `ACTIVE`) | `CRD-301` (`CLASSIC DEBIT`, `•••• 3109`) |
| `CIF10004` | Meera Iyer | `meera@sandbox.bank` | Senior Citizen | `ACC-S1` (`ACCT-****-6120`, SAVINGS, `$42,500.00`, `ACTIVE`) | `CRD-401` (`GOLD DEBIT`, `•••• 6120`) |
| `CIF10005` | Vikram Rao | `vikram@sandbox.bank` | Corporate Salary | `ACC-V1` (`ACCT-****-3390`, CURRENT, `$8,940.50`, `ACTIVE`) | `CRD-501` (`GOLD CREDIT`, `•••• 5509`), `CRD-502` (`GOLD DEBIT`, `•••• 3390`) |
| `CIF10006` | Ananya Kapoor | `ananya@sandbox.bank` | NRI | `ACC-N1` (`ACCT-****-9412`, NRE_SAVINGS, `$28,600.00`, `ACTIVE`) | `CRD-601` (`PLATINUM DEBIT`, `•••• 9412`) |

---

## MCP Tool Reference (FastMCP 4 `stdio`, Typed Input & Output Schemas)

### FX MCP Server (`mcp_servers/fx_server.py`)
- `get_exchange_rate(base_currency: str, target_currency: str) -> ExchangeRateOutput` — Fetches live ECB/Frankfurter rate (with TTL cache + stale/synthetic fallback), 6dp `Decimal`, UTC `timestamp`, `source`, `is_stale`, `cache_hit`, and optional `warning`.
- `convert_currency(amount: str | int | float, from_currency: str, to_currency: str) -> CurrencyConversionOutput` — Exact `Decimal` (`ROUND_HALF_UP`) respecting ISO-4217 minor units (`JPY: 0dp`, others `2dp`). Rejects sub-minor-unit/negative/non-finite/oversized amounts.
- `list_supported_currencies() -> SupportedCurrenciesOutput` — Lists all 10 supported ISO-4217 codes and their decimal minor units.

### Account MCP Server (`mcp_servers/account_server.py`)
> Zero LLM-exposed identity fields (`cif_number` / `customer_id` absent from every `input_schema`). Identity is verified strictly server-side from `ctx.request_context.meta["auth_token"]` (split-key HS256 MCP JWT + persisted SQLite revocation check). SQLite opened strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`).

- `get_account_balance(account_id: str | None = None) -> AccountBalanceOutput` — Returns masked `ACTIVE`/`FROZEN` accounts for verified CIF (case-insensitive `account_id`); rejects unowned/missing accounts with uniform `ACCESS_DENIED_OR_NOT_FOUND`.
- `get_recent_transactions(account_id?, limit=10, offset=0, start_date?, end_date?, tx_type?, status?, merchant_query?) -> RecentTransactionsOutput` — Strict `1 <= limit <= 50` (rejects booleans via `strict_input_validation=True`), pagination + multi-field filtering scoped strictly to verified CIF.
- `check_transaction_status(transaction_id: str) -> TransactionItem` — Case-insensitive lookup strictly for verified CIF; otherwise `ACCESS_DENIED_OR_NOT_FOUND`.
- `get_customer_cards(card_type: "DEBIT" | "CREDIT" | None = None) -> CustomerCardsOutput` — Masked card summaries (`****-****-****-XXXX`, tier, credit limit, status) scoped strictly to verified CIF.

---

## Verification & Measured Benchmarks

Run all automated verification suites locally:
```powershell
ruff check shared backend rag mcp_servers data eval scripts tests run_local.py
pytest -v
python -m eval.run_eval --live-llm
python scripts/demo_midpoint.py --save-transcript docs/midpoint_demo_transcript.md
Push-Location frontend; npm run build; Pop-Location
```

### Latest Verified Results ([eval/results/latest_eval.json](eval/results/latest_eval.json) & [eval/results/latest_eval_report.md](eval/results/latest_eval_report.md))

| Evaluation Gate | Measured Result | Target | Status |
|---|---:|---:|:---:|
| Ruff Static Lint (`shared`, `backend`, `rag`, `mcp_servers`, `data`, `eval`, `scripts`, `tests`, `run_local.py`) | **0 errors** | 0 errors | PASS |
| Isolated `pytest` Suite (7 modules: clean-clone boot, fail-closed revocation & 503 logout, Fernet SQLite PII & chat encryption, email masking & cross-IP account rate limit, `CHUNKER_VERSION = "v2.4"` metadata-hash sync / 240-token cap / YAML validation / exact-date diff bounds / `amends_topics` / BM25 dispute rescue / time & duration conflict checks / PDF xref integrity, currency + duration + tier-scoped `verify_citations()`, step-0 OOC abstention lock & strict RAG boolean validation, strict fallback account-type matching, FX observation-date & partial-provider freshness) | **161 / 161 passed** | 100% pass | PASS |
| Hybrid + CrossEncoder RAG Recall@5 (54 answerable / 65 total, strict `k=5`, `all()` expected docs) | **100.00%** | >= 90.00% | PASS |
| Hybrid + CrossEncoder RAG Hit@1 / MRR@5 / Strict NDCG@5 | **100.00% / 1.0000 / 1.0000** | >= 85% / 0.85 / 0.85 | PASS |
| Hybrid + CrossEncoder RAG Chunk-Level Precision@k (over returned chunks, `<= 5`) | **82.50%** | Reported | INFO |
| Deterministic Grounding & Citation Rate (`all()` expected docs) | **100.00%** | >= 95.00% | PASS |
| Abstention Accuracy (11 expired / conflicting / OOC eval cases, strict `issubset`) | **100.00%** | >= 90.00% | PASS |
| Warm Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max; cold warmup `5,235.4 ms`) | **170.5 ms / 271.8 ms / 376.5 ms** | <= 500 ms (p95) | PASS |
| Mandatory Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Deterministic Tool-Selection Accuracy (16 labeled cases) | **100.00%** | >= 95.00% | PASS |
| PII Detection Recall (10 cases incl. email masking) & Benign Query False-Positive Rate (20 cases) | **100.00% / 0.00%** | >= 95% / < 5% | PASS |
| **Stratified Live-LLM Benchmark (`primary:gemini-3.5-flash-lite`, 15 cases; `FX_LIVE_API_ENABLED=false` for deterministic FX eval; `status == "ok"`/`"denied"`/`"stale"` tool verification & ordered `L14` `get_account_balance` -> `convert_currency` check; zero `<thought>` leaks)** | **15 / 15 (100.00%)** | >= 90.00% | PASS |
| Live-LLM Verified Citation Rate (full `[DOC_ID \| ...]`) / Abstention / Tool-Chaining | **100% / 100% / 100%** | >= 95% / 100% / 90% | PASS |
| Live-LLM End-to-End Latency (p50 / p95 / max) | **7,319.0 ms / 13,150.4 ms / 13,502.2 ms** | Reported | INFO |
| React + TypeScript Frontend Production Build (`tsc --noEmit && vite build`) | **0 errors** | 0 errors | PASS |

---

## Midpoint Walkthrough Evidence

- **Standalone CLI Walkthrough Script:** `python scripts/demo_midpoint.py` (prints to stdout by default; pass `--save-transcript docs/midpoint_demo_transcript.md` to persist; requires zero frontend/Node.js setup; isolates every run with unique per-run session IDs)
- **Saved Live-LLM Walkthrough Transcript:** [docs/midpoint_demo_transcript.md](docs/midpoint_demo_transcript.md) (16/16 turns live on `primary:gemini-3.5-flash-lite`: dynamic `list_tools` schemas, `GET /api/auth/me` HTTP `200`, `401` anonymous + `403` retail non-admin fail-closed protection on `/api/admin/fx-mode`, 2024 vs 2026 vs 2027 temporal versioning, colloquial CD early break, expired-only / conflicting-source / out-of-corpus Turn 3.7 student-card `abstained=True` & zero citations, live ECB JPY 0dp conversion + stale FX advisory warning + `abstained=True` FX outage handling, multi-turn Account MCP coreference + cards + fresh-session composite `(Account + Policy RAG) -> FX` chaining verified across `logs/mcp_audit.jsonl` and `logs/audit.jsonl`, cross-CIF denial, and clean masked JSONL excerpts).

---

## Troubleshooting

- **First-run startup latency:** Local `all-MiniLM-L6-v2` and `cross-encoder/ms-marco-MiniLM-L-6-v2` models are pre-warmed asynchronously in a non-blocking background lifespan thread during FastAPI startup so `/api/health` responds immediately; `run_local.py` polls `/api/health` until ready (~6s cold warmup).
- **Rebuilding SQLite or Chroma cleanly:** Ensure `.env` exists first (auto-bootstrapped on first run of `python run_local.py`, `python -m eval.run_eval`, or `python scripts/demo_midpoint.py`, or copy `.env.example` to `.env` with valid keys), then run `python -m data.seed_db` and `python -m rag.ingest`.
- **Offline operation:** Set `FX_LIVE_API_ENABLED=false` (or leave offline — FX MCP automatically falls back to cached/synthetic rates) and leave `LLM_API_KEY` empty or point to a local Ollama endpoint (`qwen3.6:35b-a3b`).

---

## Known Boundaries (Midpoint Scope)

1. **Read-Only Banking Operations:** By design, no money transfer, card issuance, or account mutation tools exist.
2. **Single-Node Local Persistence:** SQLite WAL and local persistent Chroma run on disk without multi-node HA clustering (production deployments would swap SQLite for PostgreSQL/Redis).
3. **Regex + Structural Guardrails (Phase 3 Preview):** Basic PII/prompt-injection filters are present as defense-in-depth; full Phase 3 ML moderation & compliance guardrails remain scoped for Weeks 7+.
