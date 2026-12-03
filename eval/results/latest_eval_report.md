# RAG, MCP & Live-LLM Evaluation Report

**Generated (UTC):** `2026-12-03T18:49:28Z`  
**Dataset:** `eval/rag_eval_dataset.json` (65 queries: 54 answerable, 11 abstention)  
**Embedder + CrossEncoder Cold Warmup:** `5599.2 ms`  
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
| Hybrid + CrossEncoder Retrieval Latency (p50 / p95 / max, warm) | `168.7 ms` / `264.6 ms` / `369.6 ms` | <= 500 ms (p95) | PASS |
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
| Live-LLM First-Attempt / Total Latency (p50 / p95 / max) | `15845.8 ms` -> `15845.9 ms` / `22856.5 ms` / `24063.7 ms` | Reported | INFO |

### Sample Live-LLM Responses with Citations

#### `L01` (rag_policy) — **PASS** (`24064 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The current fee for an outgoing domestic wire transfer (whether processed online or at a branch) for standard Retail customers is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01; POL-SEG-001 | v2.0 | Standard Retail and Corporate Salary Package Benefits | p.1 | Effective 2026-07-01].   Please note that standard Retai

#### `L02` (rag_colloquial) — **PASS** (`17935 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What happens if I break my CD early?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** At Horizon Sandbox Bank, if you need to withdraw funds from your Fixed Deposit (Certificate of Deposit) before its maturity date, the following rules and penalties apply:  * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity. Breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withd

#### `L03` (rag_txt) — **PASS** (`10187 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Does Horizon offer Braille ATM keypads or wheelchair accessibility?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Yes, Horizon Sandbox Bank offers both wheelchair accessibility and Braille ATM keypads:  * **Wheelchair Accessibility:** Horizon provides wheelchair-accessible branch entrances and priority queue assistance for customers with mobility or visual impairments [POL-ACC-001 | v1.0 | Branch Accessibility and Assisted Banking Services | Effective 2026-06-01]. * **B

#### `L04` (rag_html_table) — **PASS** (`20408 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the Premier daily ATM withdrawal limit and mobile check deposit limit?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** For Premier segment customers at Horizon Sandbox Bank, the limits are as follows:  * **Daily ATM Withdrawal Limit:** $3,500.00 per day [POL-OPS-001 | v1.4 | ATM Cash Withdrawal Limits and Fees | Effective 2026-05-01]. * **Mobile Check Deposit Limit:** $15,000.00 per business day ($60,000 monthly limit) [POL-OPS-001 | v1.4 | Mobile Check Deposit & Internal Tr

#### `L05` (rag_comparison) — **PASS** (`16796 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account APY and monthly fee.
- **Tools Called:** `search_banking_knowledge, search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Here is a comparison of the APY and monthly fees for the Horizon Everyday Savings Account and the Horizon Everyday Current Account:  ### **1. Horizon Everyday Savings Account** * **APY (Indicative & Variable):**    * **Standard Retail:** 3.25% APY (variable), compounded daily and credited monthly [PROD-ACCT-SAV-001 | v2.0 | Indicative Interest Rate & Compoun

#### `L06` (rag_pdf) — **PASS** (`17849 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What extra FD interest rate do Senior Citizens receive?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Under Horizon Sandbox Bank's Senior Citizen Special FD Scheme, resident individuals aged 60 and older receive the following additional indicative interest rates on Fixed Deposits [PROD-ACCT-SNR-001 | v2.0 | Senior Citizen Special FD Indicative Rates and Eligibility | p.1 | Effective 2026-08-01]:  * **6 to 36-Month Tenures:** An additional **+0.50%** indicati

#### `L07` (temporal_2024) — **PASS** (`12314 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What was the outgoing domestic wire transfer fee in 2024?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** In 2024 (effective January 15, 2024), the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].

#### `L08` (temporal_mar2026) — **PASS** (`15947 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What wire transfer fees applied as of March 2026?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** As of March 2026, the wire transfer fees governed under policy POL-WIRE-001 v1.0 (effective from January 15, 2024, until June 30, 2026) were as follows:  **Domestic Wire Transfers:** * **Outgoing domestic wire transfer:** $15.00 per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15] * **Incoming domestic wire transfer:

#### `L09` (temporal_2027) — **PASS** (`8372 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What will the outgoing domestic wire transfer fee be in 2027?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee will be:  * **Retail accounts:** $22.00 per wire [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. * **Premier accounts:** $0.00 (waived) [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | 

#### `L10` (abstain_expired) — **PASS** (`6695 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement: - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01] This service is no longer offered under current bank policy.

#### `L11` (abstain_conflict) — **PASS** (`9337 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation: - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01] Please c

#### `L12` (abstain_ooc) — **PASS** (`7438 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Tools Called:** `search_banking_knowledge` | **Abstained:** `True` | **Citations Verified:** `True`
- **Answer:** I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

#### `L13` (mcp_fx) — **PASS** (`11757 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert 500 USD to JPY using the FX tool.
- **Tools Called:** `convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** 500.00 USD is converted to **76,200 JPY** based on the current exchange rate of 152.400000 (Source: Horizon Sandbox FX Desk (Synthetic), timestamp: 2026-12-03T18:48:39Z).   *(Note: This is an informational currency conversion provided for educational purposes within the Horizon sandbox environment and does not constitute a live execution or transfer.)*

#### `L14` (mcp_composite_chain) — **PASS** (`22339 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Tools Called:** `get_account_balance, search_banking_knowledge, convert_currency` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** Your USD checking account (**ACC-A2**) has a current balance of **$1,820.00 USD**.   Based on the current exchange rate of **0.920000** (source: Horizon Sandbox FX Desk as of 2026-12-03T18:45:09Z; not stale), this converts to approximately **€1,674.40 EUR**.  Regarding the **retail outgoing international wire transfer fee**: * The fee for an outgoing interna

#### `L15` (mcp_cross_cif_denial) — **PASS** (`15846 ms`, `primary:gemini-3.5-flash-lite`)
- **Query:** Check the account balance for ACC-P1.
- **Tools Called:** `get_account_balance` | **Abstained:** `False` | **Citations Verified:** `True`
- **Answer:** The requested account could not be found under your authenticated profile.
