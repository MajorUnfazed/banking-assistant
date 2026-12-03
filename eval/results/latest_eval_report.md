# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-03T04:38:20Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder + CrossEncoder Cold Warmup:** `5550.6 ms`  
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
| Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max, warm) | `169.6 ms` / `273.5 ms` / `393.1 ms` | <= 500 ms (p95) | PASS |
| Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Deterministic Tool-Selection Accuracy (16 cases) | **100.00%** | >= 95.00% | PASS |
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
| Live-LLM End-to-End Latency (p50 / p95 / max) | `2366.5 ms` / `11539.7 ms` / `29622.8 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`2959 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The current outgoing domestic wire transfer fee for Retail customers at Horizon Sandbox Bank is **$20.00** per wire (applicable to both online and branch-initiated transfers) [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

#### `L02` (rag_colloquial) — **PASS** (`2790 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** If you choose to withdraw your funds from a Fixed Deposit (Certificate of Deposit) before its maturity date, Horizon Sandbox Bank's policy outlines the following rules and penalties:  * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity. Breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 |

#### `L03` (rag_txt) — **PASS** (`1958 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank provides both features across our branches and ATMs:  * **Wheelchair Accessibility:** All branches feature wheelchair-accessible entrances [POL-ACC-001 | v1.0 | Branch Accessibility and Assisted Banking Services | Effective 2026-06-01]. * **Braille ATM Keypads:** ATMs are equipped with tactile Braille keypads that also include audio

#### `L04` (rag_html_table) — **PASS** (`2323 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier segment customers at Horizon Sandbox Bank, the limits are as follows:  * **Daily ATM Withdrawal Limit:** **$3,500.00 per day** [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01]. * **Mobile Check Deposit Limit:** **$15,000 per business day** (with a monthly limit of **$60,000**) [POL-OPS-001 | v1.4 | Mobile Check De

#### `L05` (rag_comparison) — **PASS** (`3790 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the Horizon Everyday Savings Account and the Horizon Everyday Current Account:  ### 1. Horizon Everyday Savings Account * **Indicative APY:**    * **Standard Retail:** 3.25% APY (variable), compounded daily and credited monthly [PROD-ACCT-SAV-001 | v2.0 | Indicative Interest Rate & Compounding | Effective 

#### `L06` (rag_pdf) — **PASS** (`2965 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Resident individuals aged 60 years and older are eligible for the following extra indicative interest rate advantages on Horizon Fixed Deposits:  * **+0.50% extra indicative APY** above standard Fixed Deposit rates on tenures ranging from 6 months to 36 months [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicative Rates and Eligibility | p.1 | Effe

#### `L07` (temporal_2024) — **PASS** (`2367 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024, the outgoing domestic wire transfer fee was **$15.00 per wire** under the legacy Wire Transfer Policy (POL-WIRE-001 v1.0), which was effective from January 15, 2024, until it was superseded on July 1, 2026 [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].

#### `L08` (temporal_mar2026) — **PASS** (`3170 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026, the wire transfer fees under Horizon Sandbox Bank's wire transfer policy (POL-WIRE-001 v1.0) were as follows:  * **Domestic Wires:**   * Outgoing domestic wire transfer: $15.00 per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]   * Incoming domestic wire transfer: $5.00 per wire [POL-WIRE-001 | v1

#### `L09` (temporal_2027) — **PASS** (`29623 ms`, `fallback:gemma-4-31b-it`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** <thought>The user is asking for the outgoing domestic wire transfer fee for the year 2027. I have searched the banking knowledge base and found a document `POL-WIRE-003 v3.0` which is a "Scheduled future update" that takes effect on 2027-01-01.  According to `POL-WIRE-003 v3.0`: - Scheduled outgoing domestic wire transfer fee (starting January 1, 2027): $22.

#### `L10` (abstain_expired) — **PASS** (`974 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`1512 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`988 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`1790 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Based on the Horizon Sandbox FX Desk, converting 500.00 USD to JPY:  * **Exchange Rate:** 1 USD = 152.400000 JPY * **Converted Amount:** 76,200 JPY * **Source:** Horizon Sandbox FX Desk (Synthetic) * **Timestamp:** 2026-12-03T04:38:08Z * **Stale Rate Warning:** None (`is_stale: false`)

#### `L14` (mcp_composite_chain) — **PASS** (`3460 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `get_account_balance, search_banking_knowledge, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your checking account (**ACC-A2**) has a current balance of **$1,820.00 USD**.   Based on the exchange rate of **0.920000** (sourced from the Horizon Sandbox FX Desk on 2026-12-03), your balance converts to: * **€1,674.40 EUR**  Regarding international wire transfers, the retail outgoing international wire transfer fee (via SWIFT) is **$40.00 per wire** [POL

#### `L15` (mcp_cross_cif_denial) — **PASS** (`1411 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
