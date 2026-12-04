# Horizon Sandbox Bank — Intelligent Conversational Banking Assistant (Hybrid RAG + FastMCP 4)

> **Educational Sandbox Prototype Only:** Operates over synthetic customer accounts, synthetic test cards (`4000-0000-0000-xxxx`), synthetic banking policies/products, and public read-only ECB exchange rates (with synthetic offline fallback). Zero real customer data, live card numbers, or money-movement operations.

---

## Key Capabilities

- **Zero-Trust Cross-Customer Isolation, Delegated Revocation & Fail-Closed Admin Controls (Mandatory Security Gate: `PASS`):**
  - Users authenticate with CIF number or email (`customers.email_hash` HMAC-SHA256 blind index) + PBKDF2-HMAC-SHA256 (`600,000` iterations run off the event loop via `asyncio.to_thread`, constant-time missing-user timing equalization, canonical cross-IP/alias **`10/60s` per-account** + **`25/60s` per-IP** synchronized brute-force `429` rate limiting with `Retry-After` headers and bounded `1024`-bucket eviction) to receive a signed HS256 session JWT (`typ="session"`, required claims `exp/iat/sub/jti`).
  - `/api/admin/fx-mode` is **100% fail-closed**: requires both a valid Bearer session JWT **and** a matching `X-Admin-Key` header against `ADMIN_API_KEY` (returns `401` anonymous, `403` for authenticated non-admin retail callers or when `ADMIN_API_KEY` is unset).
  - `/api/auth/logout` enforces **strict fail-closed token revocation** with retry resilience: `revoke_token()` normalizes `expires_at` in UTC, persists SHA-256 token hashes to SQLite (`revoked_tokens`), and raises `RevocationPersistenceError` -> HTTP `503` if durability fails (while `verify_cif_token_for_logout()` allows retrying logout cleanly until durable DB persistence succeeds, and `is_token_revoked()` fails closed on any DB/table error). `data/seed_db.py` and `ensure_db_schema_migrated()` also maintain a `revocation_meta` (`min_valid_iat`) watermark protected by SQLite `BEFORE UPDATE` / `BEFORE DELETE` monotonic triggers (`trg_revocation_meta_monotonic_update`, `trg_revocation_meta_no_delete`), advancing monotonically (without lowering any existing future cutoff) whenever `revoked_tokens`, `revocation_meta`, or `'min_valid_iat'` requires recovery on an existing database.
  - Account MCP tools **never expose `cif_number` or `customer_id`** in their LLM-visible `input_schema` (`strict_input_validation=True`, `additionalProperties: false`).
  - The trusted FastAPI orchestrator mints a short-lived (2-minute, **clamped `<= parent_exp`**) HS256 MCP JWT using a **dedicated / domain-separated signing key** (`aud="account-mcp"`, `typ="mcp_access"`, `sub=cif_number`, **mandatory bound 64-hex parent session hash `pth`**) across every runtime path (`call_account_tool()` rejects missing/invalid `session_token`) and passes it out-of-band via FastMCP 4 `meta={"auth_token", "trace_id"}`.
  - MCP subprocesses run with **least-privilege allowlisted environments** (`HORIZON_SETTINGS_NO_ENV_FILE=1`, `HORIZON_SERVICE_ROLE`), propagating resolved non-secret parent `.env` `settings` into `_build_fx_mcp_env()` / `_build_account_mcp_env()`: `fx_server.py` receives **zero** secrets, and `account_server.py` receives only `DATABASE_PATH`, `MCP_JWT_SECRET`, and `CARD_ENCRYPTION_KEY` (zero `LLM_API_KEY`, `ADMIN_API_KEY`, or session `JWT_SECRET`).
  - The Account MCP server opens SQLite strictly in **read-only URI mode** (`?mode=ro` + `PRAGMA query_only = ON`), independently verifies DB availability (`ACCOUNT_SERVICE_UNAVAILABLE` if DB file is absent), unconditionally validates `"pth"`, `min_valid_iat`, and **parent session revocation** against SQLite `revoked_tokens`/`revocation_meta`, decrypts encrypted financial and PII columns at read time (with Python post-decryption literal substring matching for `merchant_query`), masks internal DB errors (`mask_error_details=True`), logs pseudonymized CIF trails (`CIF***01#<hmac>`) to `logs/mcp_audit.jsonl`, and returns a uniform `ACCESS_DENIED_OR_NOT_FOUND` anti-oracle error.
- **Full Sensitive SQLite Encryption at Rest & Pseudonymized Auditability:**
  - Application-level Fernet encryption (`CARD_ENCRYPTION_KEY`, `enc:v1:` prefix) protects **every sensitive PII, financial, and conversational column** in SQLite: `customers.full_name`, `customers.email` (paired with an HMAC-SHA256 `email_hash` blind index), `customers.mobile_number`, `accounts.account_number`, `accounts.balance`, `cards.credit_limit`, `transactions.amount`, `transactions.merchant`, `chat_messages.content`, and `chat_messages.metadata_json` — plus Fernet-encrypted `cards.encrypted_card_number` (`card_last4` only in plaintext). Idempotent transactional `ensure_db_schema_migrated()` upgrades legacy databases in-place and runs logical SQLite compaction (`VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)`) when legacy rows are rewritten so plaintext remnants are cleared from active, freelist, and WAL SQLite pages (logical database compaction rather than full-disk forensic erasure); full-database/volume encryption (SQLCipher/KMS) remains an infrastructure deployment layer outside the local sandbox.
  - Centralized `shared/` layer (`shared/config.py`, `shared/security.py`, `shared/fx_state.py`) enforces role-scoped startup secret validation, sanitizes `X-Correlation-ID`, masks emails, dot-separated & 15-digit Amex PANs, case-insensitive Indian PANs/`ACCT-` IDs, and currency-adjacent explicit account numbers (`My account is 1234567890 USD`), strictly validates values under protected JSON/audit keys (`_is_safe_exempt_field_value()` with decimal-guarded `_SAFE_MONETARY_VALUE_RE` and `_COMPACT_PHONE_RE` rejection so compact 10-digit phone numbers/PANs smuggled under `amount`/`session_id`/`trace_id` are still redacted), pseudonymizes all `CIF#####` mentions inside `logs/audit.jsonl` and `logs/mcp_audit.jsonl` via `mask_cif_for_audit()` / `mask_cifs_in_audit_text()`, and writes per-server MCP stderr logs (`logs/mcp_fx_stderr.log`, `logs/mcp_account_stderr.log`).
- **Phase 1 — Hybrid Neural-Reranked & Temporally Version-Aware Local RAG (`rag/`):**
  - **27 multi-format corpus documents (`71` token-bounded chunks):** 18 Markdown (`.md`), 1 HTML (`.html` with preserved `<table>` schedules), 1 Plain Text (`.txt`), and **7 multi-page PDFs** (`.pdf` protected by `.gitattributes` `binary`, clean xref byte offsets with zero pypdf recovery warnings, wrapped bullets unwrapped cleanly) covering Public Policies, FAQs, Customer Segments, Accounts, Loans, and Cards — plus `SUPERSEDED`, `EXPIRED`, `UPCOMING` (`2027-01-01`), and `CONFLICTING` documents.
  - **Token-Aware Chunking (`<= 240` tokens incl. contextual header):** Hard-capped strictly under `all-MiniLM-L6-v2`'s `256`-token ceiling with capped headers (`<= 80` tokens) and binary-searched character slicing for unbroken tokens (`max=224` tokens, zero truncation warnings), strict malformed-YAML `ValueError` rejection, HTML `h1..h6`/non-`<section>`/lowercase `<meta>` preservation & nested `<section>` deduplication, strict `.txt` header detection, `rglob("*")` corpus discovery, row-aware oversized table splitting, generic ALL-CAPS PDF heading detection, real 1-based page numbers for PDFs (`null` for pageless MD/HTML/TXT), metadata-inclusive chunk `content_hash` + `amends_topics` + `source_path` metadata + `CHUNKER_VERSION = "v2.4"` + `embedding_model` drift detection (`needs_reingest()`, nested-subdirectory-safe `delete_document()` with manifest updates), `Path.resolve()` Chroma release, and unconditional HNSW orphan cleanup on both `reset=True` and `reset=False`.
  - **True Hybrid + Neural Reranking (`Chroma HNSW` + `BM25Okapi` + `RRF` + `CrossEncoder`):** Real ChromaDB `collection.query()` dense vector search + pure-Python `BM25Index` (stemming + banking synonym expansion incl. dispute acknowledgment/written synonyms + query-term coverage) fused via Reciprocal Rank Fusion (`RRF_k = 60`) and reranked locally by `cross-encoder/ms-marco-MiniLM-L-6-v2` with calibrated tail scoring, guarded `strong_ce_rescue`, and apples-to-apples `hybrid_score` active-vs-inactive comparison. Thread-safe manifest-keyed cache invalidation + self-healing collection reconnect, corpus-driven vocabulary & entity grounding (`BankingRAGRetriever.check_query_grounding()` + `check_corpus_entity_grounding()`, zero eval-hardcoded brand lists; negative `"does not include"` / `"not available for"` clause stripping; lowercase fintech/crypto user-action inquiry checks; travel-gated & sovereign-country wire location exemptions; relationship/holiday/multi-word-dispute exemptions; `IRA CD` / `Debit Card APR` / comparison OOC guards), line-topic- & tier-scoped multi-value `detect_active_numeric_conflicts()` (`$`, `%`, 12-hour `time`, and `dur:...` durations), configurable `RAG_REFERENCE_DATE` (defaults to `"today"` in runtime config; pinned to `2026-12-02` in `.env.example`, `tests/conftest.py`, `eval/run_eval.py`, and `scripts/demo_midpoint.py`), fail-closed `is_chunk_effective_on()` on invalid metadata, concurrent disjoint `amends_topics` roll-forward survival in `select_latest_rolled_upcoming_ids()`, and mixed-precision normalized comparison date upper bounds (`_collect_normalized_date_endpoints()` across ISO/MDY/DMY, Month-Year, and standalone Year tokens in `extract_version_diff_upper_date()` & `extract_temporal_intent()`), with zero fabricated lifecycle defaults and strict fail-closed `ValueError` validation of required `document_id`, canonical `CANONICAL_DOC_VERSION_RE` (`\d+(?:\.\d+){1,2}`) `version`, `validity_status`, and ISO `effective_date` / `expiry_date >= effective_date` across all 4 parsers at ingest.
  - **Programmatic Grounding & Fail-Closed Output Enforcement (`backend/orchestrator.py` + `backend/guardrails.py`):**
  - Live LLM turns run RAG off the event loop, validate `include_inactive` strictly, check original `user_message` via `check_query_grounding(user_message)` before executing LLM-rewritten `search_banking_knowledge` queries (blocking step-0, first-call, and parallel OOC query-rewrite bypasses while preserving pronoun follow-ups), enforce OOC policy abstention even if unrelated helper MCP tools (`list_supported_currencies`) succeeded while constraining genuine composite Account/FX + OOC policy turns (`_build_partial_ooc_policy_abstention_response()`, `"PARTIAL_OOC_POLICY_ABSTENTION"`) to verified tool summaries plus `format_abstained_answer()`, preserve parent `session_token` across every `_run_deterministic()` fallback, strip leaked `<thought>`/`<think>` reasoning tags, enforce `HARD_ABSTENTION_ENFORCED` / `FX_OUTAGE_ABSTENTION_ENFORCED`, run 1-turn grounded revision (even on the final tool step), and **fail closed (`FAIL_CLOSED_UNVERIFIED_OUTPUT`, `citation_verified=False`)** via `CitationVerificationResult.is_verified` across `_finalize_llm_answer()`, `_synthesize_max_steps_response()`, and deterministic RAG policy responses in `_run_deterministic()` — returning a verified MCP tool-only summary if available or safe abstention (never leaking unverified drafts).
  - `verify_citations()` combines three distinct deterministic verification layers (without claiming open-ended NLI semantic entailment): **(a) Citation authenticity** validating pipe-delimited `(document_id, canonical version, effective_date, word-aligned >=4-char section, page)` and versioned shorthand `(DOC-ID vX.Y)` tags (preventing shorthand tags from broadening explicit section-scoped citations in the same sentence) while stripping fabricated tags; **(b) Exact `Decimal`/signed/section-bound numeric grounding** binding each cited sentence strictly to its cited chunk(s)' text plus MCP tool outputs across signed amounts (`-$20`, `-3.25%`), case-insensitive ISO currencies (`usd 999`), calendar-only `_DURATION_EQUIVALENCES`, times, clause-split multi-tier sentences, and empty-evidence `require_evidence` checks; and **(c) Sentence-scoped section-bound deterministic polarity & waiver/absolute checks** catching deontic/modal inversions (`POLARITY_CONTRADICTION`) and ungrounded or scope/tier/direction-broadened waiver phrases (`UNGROUNDED_ABSOLUTE_CLAIM` rejecting `"For all members"` / tierless / mismatched-tier / mismatched-direction waivers against tier-restricted evidence) strictly within each sentence's own cited-section evidence, suppressing `CITATIONS_VERIFIED` and `**Verified Sources:**` whenever `cit_check.is_verified` is `False`.
- **Phase 2 — Two Hardened FastMCP 4 `stdio` Tool Servers (`mcp_servers/`):**
  1. `mcp_servers/fx_server.py` (3 typed tools): Live **ECB / Frankfurter API** rates parsed directly from raw JSON with exact `Decimal` precision (`json.loads(..., parse_float=Decimal, parse_int=Decimal)`, rejecting `bool` and sub-float `USD != Decimal("1")` drift), enforcing strict `base == "USD"`, strict `YYYY-MM-DD` string observation-date format with strictly non-future UTC validation (`parsed_obs <= today_utc`, zero future-day tolerance, `<= 5` days fresh, `FX_LIVE_STALE_OBSERVATION_SOURCE` on old observations), `observation_date` re-validation and unconditional `MAX_STALE_CACHE_AGE_SECONDS = 86_400` 24h ceiling above `FX_CACHE_TTL_SECONDS` on cache reads/fallback, `PEGGED_CURRENCIES = frozenset({"AED"})` attribution, full-precision `Decimal` (`ROUND_HALF_UP`) conversion with ISO-4217 minor units (`JPY: 0dp`), and `list_supported_currencies`.
  2. `mcp_servers/account_server.py` (4 typed read-only tools): `get_account_balance` (`ACTIVE`/`FROZEN`, `status != 'CLOSED'`), filtered & paginated `get_recent_transactions` (Python post-decryption literal substring `merchant_query` filtering before `[offset:offset+limit]`), `check_transaction_status`, and masked `get_customer_cards`.
- **Resilient OpenAI-Compatible Orchestrator (`backend/orchestrator.py` + `backend/deterministic_fallback.py`):**
  - Dynamic `tool_name -> server` routing populated from MCP `list_tools()` with partial-failure retry resilience, dedicated single-task `_PersistentServerWorker` per MCP server (strict AnyIO cancel-scope ownership, fail-fast timeout recycle, bounded close timeout & done-task guard, prefix-anchored domain error classification before Pydantic validation fallback), concurrent parallel tool execution via `asyncio.gather()`, `_ToolCallOutcome` & clean non-JSON `MAX_STEPS_SYNTHESIZED` summaries, loop-safe `AsyncOpenAI` pooling (`max_retries=0` for immediate ordered Gemini and Gemma failover after `gemini-3.5-flash-lite`), Gemini `thought_signature` preservation, explicit malformed-JSON recovery, latest-N chronological multi-turn history (`ORDER BY id DESC LIMIT ?`), and a decoupled composite multi-tool deterministic fallback (including strict `requested_type` matching that never silently substitutes a savings account when checking/current is absent).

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
    DB["SQLite WAL: data/banking_sandbox.db\n6 CIFs · 8 Accts (incl. FROZEN) · 8 Encrypted Cards\n36 Txns · Latest-N Chat History · revoked_tokens · revocation_meta"]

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
python run_local.py        # Windows PowerShell: .\start.ps1 | Linux/macOS: ./start.sh (mode 100755) or bash start.sh
```
- **Backend API & OpenAPI Docs:** `http://127.0.0.1:8000` (`/api/health`, `/docs`)
- **Frontend UI (when not `--backend-only`):** `http://127.0.0.1:5173`

*(To enable Live LLM mode instead of deterministic fallback, set `LLM_API_KEY` in `.env` (the fallback chain reuses it unless `LLM_FALLBACK_API_KEY` is set), or uncomment the local Ollama profile in `.env.example`.)*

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
| Isolated `pytest` Suite (7 modules: clean-clone boot, fail-closed & retry-resilient revocation + monotonic `revocation_meta.min_valid_iat` triggers & missing-metadata recovery, mandatory parent-session `pth` & clamped `parent_exp` MCP JWT binding across all fallbacks, full Fernet SQLite PII/financial/metadata encryption + logical `VACUUM` migration compaction, value-validated protected JSON/audit compact-phone & PAN masking + CIF pseudonymization, dot/Amex/context-aware PII masking, canonical synchronized login rate limit, original-query OOC rewrite guard & helper-MCP OOC enforcement, shorthand & sentence-scoped tier/direction-bound waiver verification, fail-closed `is_verified`, shared `CANONICAL_DOC_VERSION_RE` ingest validation, mixed-precision normalized temporal endpoints, `.env` resolved-settings least-privilege MCP envs, raw-JSON `Decimal` FX parsing & 24h cache ceiling, correlated raw Account+FX `L14` eval check & structured demo provenance) | **204 / 204 passed** | 100% pass | PASS |
| Hybrid + CrossEncoder RAG Recall@5 (54 answerable / 65 total, strict `k=5`, `all()` expected docs) | **100.00%** | >= 90.00% | PASS |
| Hybrid + CrossEncoder RAG Hit@1 / MRR@5 / Strict NDCG@5 | **100.00% / 1.0000 / 1.0000** | >= 85% / 0.85 / 0.85 | PASS |
| Hybrid + CrossEncoder RAG Chunk-Level Precision@k (over returned chunks, `<= 5`) | **82.50%** | Reported | INFO |
| Deterministic Grounding & Citation Rate (`all()` expected docs + `citation_verified` + forbidden check) | **100.00%** | >= 95.00% | PASS |
| Abstention Accuracy (11 expired / conflicting / OOC eval cases, strict `issubset`) | **100.00%** | >= 90.00% | PASS |
| Warm Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max; cold warmup `5,599.7 ms`) | **165.0 ms / 247.0 ms / 348.4 ms** | <= 500 ms (p95) | PASS |
| Mandatory Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Deterministic Tool-Selection Accuracy (16 labeled cases) | **100.00%** | >= 95.00% | PASS |
| PII Detection Recall (10 cases) & Benign Query False-Positive Rate (20 cases) | **100.00% / 0.00%** | >= 95% / < 5% | PASS |
| Prompt-Injection Detection Rate & Unauthorized Actions | **100.00% / 0** | >= 95% / 0 | PASS |
| Negative Guardrail Verifier Fixtures (wrong currency, negative sign, cross-section, wrong tier) | **PASS (4/4 caught)** | PASS | PASS |
| **Stratified Live-LLM Benchmark (`primary:gemini-3.5-flash-lite`, 15 cases; `FX_LIVE_API_ENABLED=false`; first-attempt + eventual tracking; strict correlated `L14` raw `ACC-A2` `$1,820.00 USD` + `convert_currency` `USD -> EUR` `1674.40` trace verification; zero `<thought>` leaks)** | **First-Attempt 100.00% (15/15, retries=0) · Eventual 100.00% (15/15)** | >= 90.00% | PASS |
| Live-LLM Verified Citation Rate (full `[DOC_ID \| ...]`) / Abstention / Tool-Chaining | **100% / 100% / 100%** | >= 95% / 100% / 90% | PASS |
| Live-LLM First-Attempt / Total Latency (p50 / p95 / max) | **8,626.5 ms -> 8,626.5 ms / 11,711.3 ms / 13,386.2 ms** | Reported | INFO |
| React + TypeScript Frontend Production Build (`tsc --noEmit && vite build`) | **0 errors** | 0 errors | PASS |

---

## Midpoint Walkthrough Evidence

- **Standalone CLI Walkthrough Script:** `python scripts/demo_midpoint.py` (prints to stdout by default; pass `--save-transcript docs/midpoint_demo_transcript.md` to persist; requires zero frontend/Node.js setup; isolates every run with unique per-run session IDs)
- **Saved Live-LLM Walkthrough Transcript:** [docs/midpoint_demo_transcript.md](docs/midpoint_demo_transcript.md) (16/16 turns on `primary:gemini-3.5-flash-lite`: dynamic `list_tools` schemas, `GET /api/auth/me` HTTP `200`, `401` anonymous + `403` retail non-admin fail-closed protection on `/api/admin/fx-mode`, 2024 vs 2026 vs 2027 temporal versioning, colloquial CD early break, expired-only / conflicting-source / out-of-corpus Turn 3.7 student-card `abstained=True` & zero citations, honestly labeled live ECB JPY 0dp conversion + stale FX advisory warning + `abstained=True` FX outage handling, multi-turn Account MCP coreference + cards + fresh-session composite `(Account + Policy RAG) -> FX` chaining verified across `logs/mcp_audit.jsonl` and `logs/audit.jsonl`, cross-CIF denial, and correlation-ID-filtered masked JSONL audit excerpts).

---

## Troubleshooting

- **First-run startup latency:** Local `all-MiniLM-L6-v2` and `cross-encoder/ms-marco-MiniLM-L-6-v2` models are pre-warmed asynchronously in a non-blocking background lifespan thread during FastAPI startup so `/api/health` responds immediately; `run_local.py` polls `/api/health` until ready (~6s cold warmup).
- **Rebuilding SQLite or Chroma cleanly:** Ensure `.env` exists first (`run_local.py`, `eval/run_eval.py`, and `scripts/demo_midpoint.py` auto-create `.env` or repair placeholder secrets even if `.env.example` is absent; `ensure_db_schema_migrated()` upgrades legacy DBs in-place), then run `python -m data.seed_db` and `python -m rag.ingest`.
- **Creating submission/evaluation ZIP archives without dropping dotfiles:** Always package from git so `.env.example` and `.gitattributes` are included:
  ```powershell
  git archive -o banking-assistant-phase1-2-evaluation.zip HEAD
  ```
- **Offline operation:** Set `FX_LIVE_API_ENABLED=false` (or leave offline — FX MCP automatically falls back to cached/synthetic rates) and leave `LLM_API_KEY` empty or point to a local Ollama endpoint (`qwen3.6:35b-a3b`).

---

## Known Boundaries (Midpoint Scope)

1. **Read-Only Banking Operations:** By design, no money transfer, card issuance, or account mutation tools exist.
2. **Single-Node Local Persistence:** SQLite WAL and local persistent Chroma run on disk without multi-node HA clustering (production deployments would swap SQLite for PostgreSQL/Redis).
3. **Deterministic + Regex Guardrails (Non-NLI Boundary; Phase 3 Preview):** Output verification enforces deterministic citation authenticity, exact `Decimal`/signed/section-bound numeric checks, and deterministic deontic polarity/universal-waiver checks alongside regex PII/prompt-injection filters; open-ended NLI semantic entailment and ML moderation remain scoped for Phase 3 (Weeks 7+).
