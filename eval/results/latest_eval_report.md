# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-02T14:35:48Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder Cold Warmup:** `11816.2 ms`

## 1. Hybrid Retrieval (BM25 + Dense + RRF) & System Metrics

| Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| Retrieval Recall@5 (all expected docs) | **100.00%** | >= 90.00% | PASS |
| Retrieval Hit@1 | **100.00%** | >= 85.00% | PASS |
| Mean Reciprocal Rank (MRR) | **1.0000** | >= 0.8500 | PASS |
| NDCG@5 | **1.0000** | >= 0.8500 | PASS |
| Precision@k (chunk-level) | **81.20%** | Reported | INFO |
| Deterministic Grounding & Citation Rate (`all()` docs) | **100.00%** | >= 95.00% | PASS |
| Abstention Accuracy (11 cases) | **100.00%** | >= 90.00% | PASS |
| Hybrid Retrieval Latency (p50 / p95 / max, warm) | `208.8 ms` / `245.4 ms` / `282.0 ms` | <= 500 ms (p95) | PASS |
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
| Live-LLM End-to-End Latency (p50 / p95 / max) | `3233.6 ms` / `5203.1 ms` / `5766.0 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`3673 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Retail customers, the current outgoing domestic wire transfer fee (available via online banking or in branch) is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

#### `L02` (rag_colloquial) — **PASS** (`3234 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** According to Horizon Sandbox Bank's Fixed Deposit (Certificate of Deposit) policy [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]:  * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity. Breaking a Fixed Deposit requires closing the entire certificate. * **Early Withdrawal Penalties:*

#### `L03` (rag_txt) — **PASS** (`3113 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank provides both wheelchair accessibility and Braille ATM keypads.   According to our branch accessibility policies: * **Wheelchair Accessibility:** Horizon branches feature wheelchair-accessible entrances, along with priority queue assistance for customers with mobility or visual impairments [POL-ACC-001 | v1.0 | Branch Accessibility 

#### `L04` (rag_html_table) — **PASS** (`3586 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier account holders, the limits are as follows:  * **Daily ATM Cash Withdrawal Limit:** $3,500.00 per day [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01]. * **Mobile Check Deposit Limit:** $15,000.00 per business day ($60,000 monthly limit) [POL-OPS-001 | v1.4 | Mobile Check Deposit & Internal Transfer Limits | Effec

#### `L05` (rag_comparison) — **PASS** (`4962 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the Horizon Everyday Savings Account and the Horizon Everyday Current Account:  ### 1. Horizon Everyday Savings Account * **APY (Annual Percentage Yield):**    * **Standard Retail Tier:** Indicative interest rate of **3.25% APY** (variable), compounded daily and credited monthly [PROD-ACCT-SAV-001 | v2.0 |

#### `L06` (rag_pdf) — **PASS** (`3251 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Senior Citizens receive an extra indicative interest rate bonus on Horizon Fixed Deposits [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicative Rates and Eligibility | p.1 | Effective 2026-08-01]:  * **Tenures from 6 months to 36 months:** An extra **+0.50%** indicative APY above standard Fixed Deposit rates [PROD-ACCT-SNR-001 | v2.0 | Senior Citi

#### `L07` (temporal_2024) — **PASS** (`2984 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024 (under Wire Transfer Policy POL-WIRE-001 v1.0), the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].   *(Note: This historical fee was effective starting January 15, 2024, and has since been superseded.)*

#### `L08` (temporal_mar2026) — **PASS** (`3745 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026, the wire transfer fees governed by Horizon Sandbox Bank's Wire Transfer Policy (POL-WIRE-001 v1.0) were as follows:  **Domestic Wires:** * Outgoing domestic wire transfer: $15.00 per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]. * Incoming domestic wire transfer: $5.00 per wire [POL-WIRE-001 | v

#### `L09` (temporal_2027) — **PASS** (`3977 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fees under Policy POL-WIRE-003 v3.0 are as follows:  * **Retail Accounts:** $22.00 per wire [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01] * **Premier Accounts:** $0.00 (fee waiver applies) [POL-WIRE-003 | v3.0 | Scheduled 202

#### `L10` (abstain_expired) — **PASS** (`792 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`1034 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`1893 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`2205 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Based on the current exchange rate from the Horizon Sandbox FX Desk, here is the conversion:  - **Amount:** 500.00 USD - **Exchange Rate:** 1 USD = 152.400000 JPY - **Converted Amount:** 76,200 JPY - **Source:** Horizon Sandbox FX Desk (Synthetic) - **Timestamp:** 2026-12-02 14:35:33 UTC

#### `L14` (mcp_composite_chain) — **PASS** (`5766 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `get_account_balance, search_banking_knowledge, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your checking account **ACC-A2** has a balance of **$1,820.00 USD**.   Using the current exchange rate (0.920000 USD to EUR), this converts to **€1,674.40 EUR** (as of 2026-12-02T14:33:45Z; rate source: Horizon Sandbox FX Desk).  Regarding the retail outgoing international wire transfer fee: * **Outgoing International Wire Transfer (SWIFT):** **$40.00** per 

#### `L15` (mcp_cross_cif_denial) — **PASS** (`1651 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
