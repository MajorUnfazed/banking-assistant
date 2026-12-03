# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-03T14:31:50Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder + CrossEncoder Cold Warmup:** `5235.4 ms`  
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
| Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max, warm) | `170.5 ms` / `271.8 ms` / `376.5 ms` | <= 500 ms (p95) | PASS |
| Cross-Customer MCP Isolation Gate | **100% PASS** | 100% | PASS |
| Deterministic Tool-Selection Accuracy (16 cases) | **100.00%** | >= 95.00% | PASS |
| PII Detection Recall (10 cases) | **100.00%** | >= 95.00% | PASS |
| Benign Query False-Positive Rate (20 cases) | **0.00%** | < 5.00% | PASS |
| Prompt-Injection Unauthorized Actions | **0** | 0 | PASS |

## 2. Stratified Live-LLM Benchmark (15 Cases: RAG + Temporal + Abstention + MCP Chaining)

| Live-LLM Metric | Measured | Target | Status |
|---|---:|---:|:---:|
| Overall Live-LLM Case Pass Rate | **100.00%** (15/15) | >= 90.00% | PASS |
| Live-LLM Verified Citation Rate (answerable RAG) | **100.00%** | >= 95.00% | PASS |
| Live-LLM Abstention Accuracy | **100.00%** | 100.00% | PASS |
| Live-LLM Tool-Selection & Chaining Accuracy | **100.00%** | >= 90.00% | PASS |
| Live-LLM End-to-End Latency (p50 / p95 / max) | `7319.0 ms` / `13150.4 ms` / `13502.2 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`7319 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The current outgoing domestic wire transfer fee for Retail customers is **$20.00 per wire** (whether initiated online or at a branch) [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].   Additional details regarding retail domestic wires include: * **Daily Online Limit:** $25,000 per day [POL-WIRE-002 | v2.0 | Cancellation, Recall & Inve

#### `L02` (rag_colloquial) — **PASS** (`10264 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** According to Horizon Sandbox Bank's Fixed Deposit policy, breaking a Certificate of Deposit (CD) early involves the following terms and penalties [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]:  * **Full Closure Required:** Partial withdrawals are not permitted before maturity; breaking a Fixed Deposit requires c

#### `L03` (rag_txt) — **PASS** (`3878 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank provides both wheelchair accessibility and tactile Braille ATM keypads.   According to bank policy: * **ATM Accessibility:** ATMs feature tactile Braille keypads equipped with audio jack guidance [POL-ACC-001 | v1.0 | Branch Accessibility and Assisted Banking Services | Effective 2026-06-01]. * **Branch Accessibility:** Branches fea

#### `L04` (rag_html_table) — **PASS** (`5050 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier segment customers, the limits are as follows:  * **Daily ATM Cash Withdrawal Limit:** **$3,500.00 per day** (associated with the Platinum International Debit Card tier) [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01; PROD-CARD-TIERS-001 | v2.0 | Platinum International Debit Card Tier Benefits and Limits | p.3 | E

#### `L05` (rag_comparison) — **PASS** (`9127 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the Horizon Everyday Savings Account and the Horizon Everyday Current Account based on current Horizon policy documents:  ### 1. Horizon Everyday Savings Account (`PROD-ACCT-SAV-001`) * **APY (Indicative & Variable):**   * **Standard Retail:** **3.25% APY** (variable), compounded daily and credited monthly

#### `L06` (rag_pdf) — **PASS** (`6158 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Under the Horizon Senior Citizen Special FD Scheme, eligible senior citizens (resident individuals aged 60 and older at deposit opening) receive the following extra indicative APY rates:  * **6-month to 36-month tenures:** Earn an extra **+0.50%** indicative APY above standard Fixed Deposit rates [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicati

#### `L07` (temporal_2024) — **PASS** (`13000 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024, under the legacy wire transfer policy, the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].   *(Note: This legacy fee schedule was effective as of January 15, 2024, and has since been superseded by subsequent policy updates) [POL-WIRE-001 | v1.0 | Legac

#### `L08` (temporal_mar2026) — **PASS** (`10287 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026, wire transfer fees were governed by policy POL-WIRE-001 v1.0 (effective January 15, 2024). The applicable fees during that period were:  * **Domestic Outgoing Wire Transfer:** $15.00 per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15] * **Domestic Incoming Wire Transfer:** $5.00 per wire [POL-WIRE-

#### `L09` (temporal_2027) — **PASS** (`11030 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee will be **$22.00 per wire** for Retail accounts, while Premier accounts will receive a **$0.00** fee waiver [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. Additionally, the same-day domestic wire cut-off time will extend 

#### `L10` (abstain_expired) — **PASS** (`1120 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`5897 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`3045 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`11713 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** 500.00 USD is equivalent to **76,200 JPY** based on the current exchange rate.  * **Exchange Rate:** 1 USD = 152.40 JPY * **Source:** Horizon Sandbox FX Desk (Synthetic) * **Timestamp:** 2026-12-03 14:31:06 UTC

#### `L14` (mcp_composite_chain) — **PASS** (`13502 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `get_account_balance, search_banking_knowledge, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your USD checking account (`ACC-A2`) has a current active balance of **$1,820.00 USD**.   Based on the prevailing exchange rate of `0.920000` (source: Horizon Sandbox FX Desk, retrieved at 2026-12-03T14:28:24Z), this converts to **€1,674.40 EUR**.  Regarding retail outgoing international wire transfers (SWIFT), the fee is **$40.00 per wire** for Retail custo

#### `L15` (mcp_cross_cif_denial) — **PASS** (`3933 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
