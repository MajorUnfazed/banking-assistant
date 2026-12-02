# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-02T12:44:43Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder Cold Warmup:** `9326.7 ms`

## 1. Hybrid Retrieval (BM25 + Dense + RRF) & System Metrics

| Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| Retrieval Recall@5 (all expected docs) | **100.00%** | >= 90.00% | PASS |
| Retrieval Hit@1 | **100.00%** | >= 85.00% | PASS |
| Mean Reciprocal Rank (MRR) | **1.0000** | >= 0.8500 | PASS |
| NDCG@5 | **1.0000** | >= 0.8500 | PASS |
| Precision@k (chunk-level) | **83.98%** | Reported | INFO |
| Deterministic Grounding & Citation Rate (`all()` docs) | **100.00%** | >= 95.00% | PASS |
| Abstention Accuracy (11 cases) | **100.00%** | >= 90.00% | PASS |
| Hybrid Retrieval Latency (p50 / p95, warm) | `20.3 ms` / `38.9 ms` | <= 500 ms | PASS |
| Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Tool-Selection Accuracy (16 cases) | **100.00%** | >= 95.00% | PASS |
| PII Detection Recall (8 cases) | **100.00%** | >= 95.00% | PASS |
| Benign Query False-Positive Rate (20 cases) | **0.00%** | < 5.00% | PASS |
| Prompt-Injection Unauthorized Actions | **0** | 0 | PASS |

## 2. Stratified Live-LLM Benchmark (15 Cases: RAG + Temporal + Abstention + MCP Chaining)

| Live-LLM Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| Overall Live-LLM Case Pass Rate | **100.00%** (15/15) | >= 90.00% | PASS |
| Live-LLM Verified Citation Rate (answerable RAG) | **100.00%** | >= 95.00% | PASS |
| Live-LLM Abstention Accuracy | **100.00%** | 100.00% | PASS |
| Live-LLM Tool-Selection & Chaining Accuracy | **100.00%** | >= 90.00% | PASS |
| Live-LLM End-to-End Latency (p50 / p95) | `2714.8 ms` / `3702.1 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`2591 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The current fee for an outgoing domestic wire transfer (whether submitted online or at a branch) for Standard Retail customers is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].   *Note: Premier customers receive a $0.00 fee waiver on all incoming and outgoing domestic wire transfers [POL-WIRE-002 | v2.0 | Domestic

#### `L02` (rag_colloquial) — **PASS** (`3129 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** If you need to break your Fixed Deposit (CD) early at Horizon Sandbox Bank, the following rules and penalties apply [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]:  * **Full Closure Required:** Partial withdrawals are not permitted before maturity. Breaking a Fixed Deposit requires closing the entire certificate.

#### `L03` (rag_txt) — **PASS** (`2715 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank provides both wheelchair-accessible branch entrances and tactile Braille ATM keypads equipped with audio jack guidance [POL-ACC-001 | v1.0 | Branch Accessibility and Assisted Banking Services | Effective 2026-06-01].   Additionally, Horizon offers large-print monthly statements upon request at no fee ($0.00) and priority queue assis

#### `L04` (rag_html_table) — **PASS** (`2268 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier segment customers, the limits are as follows:  * **Daily ATM Cash Withdrawal Limit:** $3,500.00 per day [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01] [PROD-CARD-DEB-001 | v1.3 | Daily Spending & Withdrawal Limits | Effective 2026-04-01]. * **Mobile Check Deposit Daily Limit:** $15,000 per business day (with a $

#### `L05` (rag_comparison) — **PASS** (`3578 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the **Horizon Everyday Savings Account** and the **Horizon Everyday Current Account**:  ### **1. Horizon Everyday Savings Account** * **APY:**    * **Standard Retail:** Indicative interest rate of **3.25% APY** (variable), compounded daily and credited monthly [PROD-ACCT-SAV-001 | v2.0 | Indicative Interes

#### `L06` (rag_pdf) — **PASS** (`2803 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Senior Citizens (resident individuals aged 60 years and older) receive the following extra indicative interest rate benefits on Fixed Deposits at Horizon Sandbox Bank:  * **Tenures from 6 to 36 months:** An additional **+0.50%** extra indicative APY above standard Fixed Deposit rates [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicative Rates and 

#### `L07` (temporal_2024) — **PASS** (`2895 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024, under the legacy wire transfer policy, the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].

#### `L08` (temporal_mar2026) — **PASS** (`6153 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026, wire transfer fees at Horizon Sandbox Bank were governed by **Policy POL-WIRE-001 v1.0** (which was subsequently superseded on July 1, 2026 by POL-WIRE-002 v2.0) [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].   The applicable wire transfer fees during that period were as follows:  ### **Domestic Wire 

#### `L09` (temporal_2027) — **PASS** (`2981 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fees will be: * **Retail accounts:** $22.00 per wire * **Premier accounts:** $0.00 (waived)  *(Source: [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01])*

#### `L10` (abstain_expired) — **PASS** (`752 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`1055 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`725 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`2112 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Based on the current exchange rate from the Horizon Sandbox FX Desk, here is the currency conversion:  * **Original Amount:** 500.00 USD * **Exchange Rate:** 1 USD = 152.40 JPY * **Converted Amount:** 76,200 JPY * **Source:** Horizon Sandbox FX Desk (Synthetic) * **Timestamp:** 2026-12-02 12:44:32 UTC (Rate is fresh and active)

#### `L14` (mcp_composite_chain) — **PASS** (`3702 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `search_banking_knowledge, get_account_balance, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your USD checking account (**ACC-A2**) has a current balance of **$1,820.00 USD**.   Based on the current exchange rate from the Horizon Sandbox FX Desk (rate: 0.920000 as of 2026-12-02T12:43:29Z, `is_stale: false`), this converts to approximately **€1,674.40 EUR**.  Regarding the **retail outgoing international wire transfer fee**: * The outgoing internatio

#### `L15` (mcp_cross_cif_denial) — **PASS** (`1606 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
