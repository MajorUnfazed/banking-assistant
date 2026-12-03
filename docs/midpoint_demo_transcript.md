# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-03T08:24:03Z`
- **Execution Mode:** `Live LLM Mode (gemini-3.5-flash-lite)`
- **MCP Transport:** Real FastMCP 4 JSON-RPC 2.0 over `stdio` subprocesses

## 1. Dynamic MCP Tool Discovery (`list_tools`)

| MCP Server | Tool Name | Input Parameters | Identity Params Exposed? |
|---|---|---|---|
| `fx` | `get_exchange_rate` | `base_currency, target_currency` | `NO (SAFE)` |
| `fx` | `convert_currency` | `amount, from_currency, to_currency` | `NO (SAFE)` |
| `fx` | `list_supported_currencies` | `(none)` | `NO (SAFE)` |
| `account` | `get_account_balance` | `account_id` | `NO (SAFE)` |
| `account` | `get_recent_transactions` | `account_id, limit, offset, start_date, end_date, tx_type, status, merchant_query` | `NO (SAFE)` |
| `account` | `check_transaction_status` | `transaction_id` | `NO (SAFE)` |
| `account` | `get_customer_cards` | `card_type` | `NO (SAFE)` |

## 2. Health, Authentication & Fail-Closed Endpoint Protection

- `GET /api/health` -> `status=ok`, `rag_chunk_count=71`, `llm_configured=True`
- `POST /api/admin/fx-mode` (anonymous) -> **HTTP 401** (`Missing or invalid Bearer token.`)
- `POST /api/admin/fx-mode` (authenticated retail customer without `X-Admin-Key`) -> **HTTP 403** (`Admin privileges (valid X-Admin-Key) required for FX simulation controls.`)
- `POST /api/auth/login` (`CIF10001`) -> **HTTP 200** (`Aarav Menon`, Segment: `Retail`, Masked Mobile: `******1223`)
- `GET /api/auth/me` (Bearer JWT verification) -> **HTTP 200** (`cif_number=CIF10001`, `segment=Retail`, `accounts=2`, `cards=1`)

## 3. Phase 1 — Hybrid RAG, Citations, Temporal Versioning & Abstention

### 3.1 Current Policy with Verifiable Citation
- **User (`CIF10001`):** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3746.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b4b4ee079135`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]

> For Retail customers, the current outgoing domestic wire transfer fee (whether initiated online or at a branch) is **$20.00** per wire [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2237.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-70cd5fb4042d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]

> In 2024, the outgoing domestic wire transfer fee for Retail customers was **$15.00** per wire [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]. This rate was effective under POL-WIRE-001 v1.0, which was later superseded on July 1, 2026.

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2978.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-ef19591d9d4d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee for Retail customers will be **$22.00** per wire [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01].

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2628.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-993bca72b0d5`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you break a Certificate of Deposit (Fixed Deposit) early with Horizon Sandbox Bank, the following rules and penalties apply:
> 
> * **No Partial Withdrawals:** Partial withdrawals are not permitted prior to maturity. Breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalty:** 
>   * For tenures of **12 months or less**, the penalty is **90 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * For tenures **longer than 12 months**, the penalty is **180 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1004.9 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-a23c54f8c9d8`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Conflicting-Source Policy Abstention
- **User (`CIF10001`):** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1129.2 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-706989ccd691`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01] ; [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]

> I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation:
> - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]
> Please confirm the active fee schedule with a Horizon Sandbox Bank advisor.

### 3.7 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4270.0 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b5b859fb6d91`
- **Tools:** `rag:search_banking_knowledge(stale), rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-CARD-PRM-001 | v2.1 | Credit Limits, Indicative APR & Penalty Charges | Effective 2026-07-15] ; [PROD-CARD-CB-001 | v2.0 | Credit Limits, Foreign Fees & Penalty Charges | Effective 2026-07-15] ; [PROD-LOAN-HOME-001 | v2.2 | Indicative Interest Rates, Tenures & Closing Fees | Effective 2026-07-01]

> Horizon Sandbox Bank does not currently offer a student credit card product under its active product offerings. 
> 
> Based on current bank records, there are no active policies or card tiers covering student credit cards [No active Horizon Sandbox Bank policy covers 'student credit' | As of 2026-12-02].
> 
> **Verified Sources:** [PROD-CARD-PRM-001 | v2.1 | Credit Limits, Indicative APR & Penalty Charges | Effective 2026-07-15] ; [PROD-CARD-CB-001 | v2.0 | Credit Limits, Foreign Fees & Penalty Charges | Effective 2026-07-15] ; [PROD-LOAN-HOME-001 | v2.2 | Indicative Interest Rates, Tenures & Closing Fees | Effective 2026-07-01]

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217, Stale Advisory & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2992.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-119d09f6d5f1`
- **Tools:** `fx:convert_currency(ok)`

> 500.00 USD is equivalent to **80,680 JPY** (Exchange rate: 1 USD = 161.36 JPY, source: European Central Bank via Frankfurter API, timestamp: 2026-12-03T08:25:12Z).

### 4.2 Stale FX Rate Advisory Warning
- **User (`CIF10001`):** What is the USD to GBP exchange rate?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2335.4 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-a6236405d6c1`
- **Tools:** `fx:get_exchange_rate(stale)`

> The current exchange rate from USD to GBP is **1 USD = 0.768100 GBP** (retrieved from the European Central Bank via Frankfurter API at 2026-12-03T06:25:20Z).
> 
> ⚠️ **Stale-Rate Warning:** This exchange rate feed is currently marked **STALE**. Please confirm live market rates before executing any transfers or transactions.

### 4.3 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2036.0 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-e7e67036f192`
- **Tools:** `fx:convert_currency(error)`

> I'm sorry, but our foreign exchange service is currently experiencing an outage. I cannot provide a live conversion rate for USD to EUR at the moment. Please try again later.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2365.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-ba38d903da28`
- **Tools:** `account:get_account_balance(ok)`

> Here are your current account balances:
> 
> * **Savings Account (ACC-A1)** (*ACCT-\*\*\*\*-8842*): **$5,420.75 USD** (Status: ACTIVE)
> * **Current Account (ACC-A2)** (*ACCT-\*\*\*\*-9910*): **$1,820.00 USD** (Status: ACTIVE)
> 
> *(As of 2026-12-03T08:25:35Z, Horizon Sandbox Core Ledger)*

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2575.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-6aac9f4d3c32`
- **Tools:** `account:get_recent_transactions(ok)`

> Here are the 2 most recent transactions for your Savings Account (ACC-A1):
> 
> 1. **TXN-9002** (Debit)
>    - **Merchant:** Apex Airlines
>    - **Amount:** -$480.00 USD
>    - **Status:** PENDING
>    - **Date:** 2026-11-26T14:40:00Z
> 
> 2. **TXN-9001** (Debit)
>    - **Merchant:** Metro Grocery
>    - **Amount:** -$125.50 USD
>    - **Status:** COMPLETED
>    - **Date:** 2026-11-24T10:15:00Z
> 
> *(Showing 2 of 6 total matching transactions, as of 2026-12-03T08:25:42Z)*

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2612.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-36be98534dcd`
- **Tools:** `account:get_customer_cards(ok)`

> Here is the summary of your card:
> 
> * **Cashback Credit Card** (*\*\*\*\*-\*\*\*\*-****-4242*)
>   - **Card ID:** CRD-101
>   - **Type:** CREDIT (Cashback Tier)
>   - **Credit Limit:** $5,000.00 USD
>   - **Status:** ACTIVE
> 
> *(As of 2026-12-03T08:25:50Z)*

### 5.4 Composite Multi-Tool Chain (Account + Policy RAG -> FX)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4653.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-339be7fc3c1c`
- **Tools:** `account:get_account_balance(ok), rag:search_banking_knowledge(ok), fx:convert_currency(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]

> Your checking account (**ACC-A2**) has a balance of **$1,820.00 USD**. 
> 
> Using the live exchange rate of **0.921150** (source: European Central Bank via Frankfurter API as of 2026-12-03T08:25:12Z), this converts to **€1,676.49 EUR**. *(Note: Exchange rates are subject to change at execution time.)*
> 
> Regarding wire transfer fees for Retail customers:
> - **Outgoing international wire transfer (SWIFT):** **$40.00** per wire [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1942.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-807a6fd930fe` | `retried=True`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1797.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b772a26a8e63`
- **Tools:** `account:check_transaction_status(denied)`

> The requested transaction could not be found under your authenticated profile.

## 7. Structured Masked Audit Log Samples (`logs/mcp_audit.jsonl` & `logs/audit.jsonl`)

### 7.1 MCP Tool Audit Trail (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-03T08:25:13.693205Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-119d09f6d5f1", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 1012.33, "error_code": null, "metadata": {"pair": "USD/JPY", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-03T08:25:20.741007Z", "server": "fx", "tool_name": "get_exchange_rate", "trace_id": "corr-a6236405d6c1", "cif_number": "ANONYMOUS", "status": "stale", "latency_ms": 1.33, "error_code": null, "metadata": {"pair": "USD/GBP", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-03T08:25:28.022667Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-e7e67036f192", "cif_number": "ANONYMOUS", "status": "error", "latency_ms": 1.27, "error_code": "FX_SERVICE_UNAVAILABLE", "metadata": {"from_currency": "USD", "to_currency": "EUR"}}
{"timestamp": "2026-12-03T08:25:35.246303Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-ba38d903da28", "cif_number": "CIF10001", "status": "ok", "latency_ms": 6.39, "error_code": null, "metadata": {"account_count": 2}}
{"timestamp": "2026-12-03T08:25:42.782929Z", "server": "account", "tool_name": "get_recent_transactions", "trace_id": "corr-6aac9f4d3c32", "cif_number": "CIF10001", "status": "ok", "latency_ms": 2.55, "error_code": null, "metadata": {"returned": 2, "total_matching": 6}}
{"timestamp": "2026-12-03T08:25:50.098798Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-36be98534dcd", "cif_number": "CIF10001", "status": "ok", "latency_ms": 2.4, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-03T08:25:58.092762Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-339be7fc3c1c", "cif_number": "CIF10001", "status": "ok", "latency_ms": 4.09, "error_code": null, "metadata": {"account_count": 1}}
{"timestamp": "2026-12-03T08:25:59.315599Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-339be7fc3c1c", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 1.6, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-03T08:26:07.490363Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-30b208b2d07b", "cif_number": "CIF10001", "status": "denied", "latency_ms": 2.83, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-03T08:26:08.237846Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-30b208b2d07b", "cif_number": "CIF10001", "status": "denied", "latency_ms": 3.31, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-03T08:26:19.341769Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-807a6fd930fe", "cif_number": "CIF10001", "status": "denied", "latency_ms": 2.19, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-03T08:26:26.094910Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-b772a26a8e63", "cif_number": "CIF10001", "status": "denied", "latency_ms": 2.81, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```

### 7.2 API Turn Audit Sample (`logs/audit.jsonl`)

```json
{"timestamp": "2026-12-03T08:26:01.533162Z", "correlation_id": "corr-339be7fc3c1c", "cif_number": "CIF10001", "event_type": "chat_turn_completed", "tools_called": ["get_account_balance", "search_banking_knowledge", "convert_currency"], "latency_ms": 4653.3, "guardrail_flags": ["CITATIONS_VERIFIED"], "payload": {"session_id": "sess-midpoint-composite-24a7cec6", "user_message": "Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.", "abstained": false, "citation_count": 1, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
{"timestamp": "2026-12-03T08:26:08.258401Z", "correlation_id": "corr-30b208b2d07b", "cif_number": "CIF10001", "event_type": "chat_turn_completed", "tools_called": ["get_account_balance"], "latency_ms": 1684.03, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-24a7cec6", "user_message": "Check balance for ACC-P1", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "deterministic-fallback"}}
{"timestamp": "2026-12-03T08:26:20.242703Z", "correlation_id": "corr-807a6fd930fe", "cif_number": "CIF10001", "event_type": "chat_turn_completed", "tools_called": ["get_account_balance"], "latency_ms": 1942.19, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-24a7cec6", "user_message": "Check balance for ACC-P1", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
{"timestamp": "2026-12-03T08:26:27.069770Z", "correlation_id": "corr-b772a26a8e63", "cif_number": "CIF10001", "event_type": "chat_turn_completed", "tools_called": ["check_transaction_status"], "latency_ms": 1797.1, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-24a7cec6", "user_message": "Check status of TXN-9004", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
```
