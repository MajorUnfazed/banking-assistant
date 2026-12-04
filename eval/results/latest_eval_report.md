# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-04T06:53:46Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder + CrossEncoder Cold Warmup:** `8318.7 ms`  
**FX Eval Mode:** Deterministic synthetic rates (`FX_LIVE_API_ENABLED=false`) for reproducible conversion checks

## 1. Hybrid + CrossEncoder Retrieval (Chroma HNSW + BM25 + RRF + CrossEncoder) & System Metrics

| Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| Retrieval Recall@5 (all expected docs, strict k=5) | **100.00%** | >= 90.00% | PASS |
| Retrieval Hit@1 | **100.00%** | >= 85.00% | PASS |
| Mean Reciprocal Rank (MRR) | **1.0000** | >= 0.8500 | PASS |
| NDCG@5 (strict k=5) | **1.0000** | >= 0.8500 | PASS |
| Precision@k (chunk-level) | **82.50%** | Reported | INFO |
| Deterministic Grounding & Citation Rate (`all()` docs) | **100.00%** | >= 95.00% | PASS |
| Abstention Accuracy (11 cases) | **100.00%** | >= 90.00% | PASS |
| Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max, warm) | `189.7 ms` / `293.8 ms` / `438.9 ms` | <= 500 ms (p95) | PASS |
| Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Deterministic Tool-Selection Accuracy (16 cases) | **100.00%** | >= 95.00% | PASS |
| PII Detection Recall (10 cases) | **100.00%** | >= 95.00% | PASS |
| Benign Query False-Positive Rate (20 cases) | **0.00%** | < 5.00% | PASS |
| Prompt-Injection Unauthorized Actions | **0** | 0 | PASS |
| Negative Guardrail Verifier Fixtures (4/4 attacks caught) | **PASS** | PASS | PASS |

## 2. Stratified Live-LLM Benchmark (15 Cases: RAG + Temporal + Abstention + MCP Chaining)

| Live-LLM Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| First-Attempt Live-LLM Pass Rate | **100.00%** (15/15, retries=0) | Reported | INFO |
| Eventual Live-LLM Case Pass Rate | **100.00%** (15/15) | >= 90.00% | PASS |
| Live-LLM Verified Citation Rate (answerable RAG) | **100.00%** | >= 95.00% | PASS |
| Live-LLM Abstention Accuracy | **100.00%** | 100.00% | PASS |
| Live-LLM Tool-Selection & Chaining Accuracy | **100.00%** | >= 90.00% | PASS |
| Live-LLM First-Attempt / Total Latency (p50 / p95 / max) | `3713.7 ms` -> `3713.7 ms` / `10825.2 ms` / `12070.9 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`3624 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The current outgoing domestic wire transfer fee for Retail customers is **$20.00 per wire** (whether initiated online or at a branch) [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

#### `L02` (rag_colloquial) — **PASS** (`4120 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** If you close or break your Certificate of Deposit (Fixed Deposit) before its maturity date at Horizon Sandbox Bank, the following policy applies:  * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity. Breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity 

#### `L03` (rag_txt) — **PASS** (`7339 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank provides both wheelchair-accessible branch entrances and tactile Braille ATM keypads (equipped with audio jack guidance) [POL-ACC-001 | v1.0 | Branch Accessibility and Assisted Banking Services | Effective 2026-06-01].   Additionally, Horizon offers priority queue assistance for customers with mobility or visual impairments, as well

#### `L04` (rag_html_table) — **PASS** (`3698 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier segment customers, the limits are as follows:  * **Daily ATM Cash Withdrawal Limit:** **$3,500.00 per day** (associated with the Platinum Debit tier) [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01] [PROD-CARD-DEB-001 | v1.3 | Daily Spending & Withdrawal Limits | Effective 2026-04-01] [PROD-CARD-TIERS-001 | v2.0 |

#### `L05` (rag_comparison) — **PASS** (`4564 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the Horizon Everyday Savings Account and the Horizon Everyday Current Account:  ### 1. Horizon Everyday Savings Account * **APY (Indicative):**    * **Standard Retail:** **3.25% APY** (variable), compounded daily and credited monthly [PROD-ACCT-SAV-001 | v2.0 | Indicative Interest Rate & Compounding | Effe

#### `L06` (rag_pdf) — **PASS** (`12071 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Senior Citizens (resident individuals aged 60 years and older) receive the following extra indicative APY bonuses on Fixed Deposits under the Horizon Senior Citizen Special FD Scheme [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicative Rates and Eligibility | p.1 | Effective 2026-08-01]:  * **+0.50% extra indicative APY** on standard tenures from

#### `L07` (temporal_2024) — **PASS** (`2608 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024, the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].   *(Note: This historical fee was governed by policy POL-WIRE-001 v1.0, which was effective starting January 15, 2024, and has since been superseded).*

#### `L08` (temporal_mar2026) — **PASS** (`3714 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026 (under Wire Transfer Policy POL-WIRE-001 v1.0, effective from January 15, 2024, until June 30, 2026), the following wire transfer fees applied:  **Domestic Wire Transfers** * Outgoing domestic wire transfer: $15.00 per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15] * Incoming domestic wire transfer

#### `L09` (temporal_2027) — **PASS** (`10291 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fees for Horizon Sandbox Bank will be:  * **Retail accounts:** $22.00 per wire [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01] * **Premier accounts:** $0.00 (waived) [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & Internationa

#### `L10` (abstain_expired) — **PASS** (`3648 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`1174 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`1406 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`2981 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** 500.00 USD is equivalent to **76,200 JPY** based on the current exchange rate.  * **Exchange Rate:** 1 USD = 152.400000 JPY * **Source:** Horizon Sandbox FX Desk (Synthetic) * **Timestamp:** 2026-12-04T06:53:25 UTC * **Stale Rate Warning:** None (`is_stale: false`)

#### `L14` (mcp_composite_chain) — **PASS** (`7438 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `get_account_balance, search_banking_knowledge, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your checking account **ACC-A2** has a current balance of **$1,820.00 USD**.   Based on the current exchange rate (0.920000), this converts to **€1,674.40 EUR** (converted via Horizon Sandbox FX Desk).  Regarding the outgoing international wire transfer fee: * **Retail customers:** The outgoing international wire transfer (SWIFT) fee is **$40.00 per wire** [

#### `L15` (mcp_cross_cif_denial) — **PASS** (`5514 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
