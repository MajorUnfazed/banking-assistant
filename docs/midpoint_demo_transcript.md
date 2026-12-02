# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-02T12:45:21Z`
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

## 2. Health, Authentication & Endpoint Protection

- `GET /api/health` -> `status=ok`, `rag_chunk_count=70`, `llm_configured=True`
- `POST /api/admin/fx-mode` (anonymous) -> **HTTP 401** (`Missing or invalid Bearer token.`)
- `POST /api/auth/login` (`CIF10001`) -> **HTTP 200** (`Aarav Menon`, Segment: `Retail`, Masked Mobile: `******1223`)

## 3. Phase 1 — Hybrid RAG, Citations, Temporal Versioning & Abstention

### 3.1 Current Policy with Verifiable Citation
- **User (`CIF10001`):** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=9726.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-90b1cdaa764d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-002 | v2.0 | Cancellation, Recall & Investigation Fees | Effective 2026-07-01]

> For Retail customers, the current fee for an outgoing domestic wire transfer (whether initiated online or at a branch) is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]. 
> 
> *(Note: The same-day processing cut-off time for domestic wires is 4:00 PM EST on business days; instructions submitted after this time are queued for the next business day [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].)*

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2484.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-5696b3ba03af`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15] ; [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-002 | v2.0 | Cancellation, Recall & Investigation Fees | Effective 2026-07-01]

> In 2024 (under legacy policy POL-WIRE-001 v1.0), the fee for an outgoing domestic wire transfer for Retail customers was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]. 
> 
> *(Note: This legacy fee schedule was superseded on July 1, 2026, by POL-WIRE-002 v2.0, which raised the fee to $20.00 [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].)*

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3105.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-dc8d47704d8d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee for Retail customers will be **$22.00 per wire** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. 
> 
> *(Note: Under the upcoming POL-WIRE-003 v3.0 policy schedule, the same-day domestic wire cut-off time also extends to 5:00 PM EST starting January 1, 2027 [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01].)*

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3115.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-969cadc27e66`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you choose to withdraw your funds from a Fixed Deposit (Certificate of Deposit) before its maturity date, the following rules and penalties apply:
> 
> * **No Partial Withdrawals:** Partial withdrawals are not permitted; breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalty:** 
>   * For tenures of **12 months or less**, the penalty is **90 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * For tenures **longer than 12 months**, the penalty is **180 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> 
> *(Note: There is a 10-calendar-day grace period following the maturity date during which you can withdraw funds or change your tenure without penalty before the certificate automatically renews for the same term at the prevailing rate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].)*

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1181.7 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-53c52b39cb1c`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1230.2 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-3d2b35f280c7`
- **Tools:** `rag:search_banking_knowledge(stale)`

> I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217 & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3471.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-2372b44deb9b`
- **Tools:** `fx:convert_currency(ok)`

> 500.00 USD is equal to **79,935 JPY** (at an exchange rate of 159.870000 JPY per USD, sourced from the European Central Bank via Frankfurter API on 2026-12-02 at 12:46:01 UTC).

### 4.2 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2504.0 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-8a89d3a8a437`
- **Tools:** `fx:convert_currency(error)`

> I am currently unable to convert currency because our foreign exchange rate service is experiencing a temporary outage. Please try again later.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2228.6 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-e1b216c73eb9`
- **Tools:** `account:get_account_balance(ok)`

> Here are your active account balances:
> 
> * **Savings Account (ACC-A1)** (`ACCT-****-8842`): **$5,420.75 USD** (Active)
> * **Current Account (ACC-A2)** (`ACCT-****-9910`): **$1,820.00 USD** (Active)
> 
> *(Retrieved from Horizon Sandbox Core Ledger as of December 2, 2026).*

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2519.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-853f890ce00f`
- **Tools:** `account:get_recent_transactions(ok)`

> Here are the 2 most recent transactions for your Savings Account (`ACC-A1`):
> 
> 1. **Apex Airlines** (`TXN-9002`)
>    - **Type:** DEBIT
>    - **Amount:** -$480.00 USD
>    - **Category:** TRAVEL
>    - **Status:** PENDING
>    - **Date:** 2026-11-26 14:40:00 UTC
> 
> 2. **Metro Grocery** (`TXN-9001`)
>    - **Type:** DEBIT
>    - **Amount:** -$125.50 USD
>    - **Category:** GROCERIES
>    - **Status:** COMPLETED
>    - **Date:** 2026-11-24 10:15:00 UTC
> 
> *(Showing 2 of 6 total matching transactions for this account).*

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1972.7 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-52e107dcd3ee`
- **Tools:** `account:get_customer_cards(ok)`

> Here is your active card:
> 
> * **Cashback Credit Card** (`CRD-101`)
>   - **Type:** CREDIT (Cashback Tier)
>   - **Card Number:** `****-****-****-4242`
>   - **Credit Limit:** $5,000.00 USD
>   - **Status:** ACTIVE
> 
> *(Retrieved as of December 2, 2026).*

### 5.4 Composite Multi-Tool Chain (Account -> FX -> Policy RAG)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3452.7 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-86b785ec996c`
- **Tools:** `rag:search_banking_knowledge(ok), fx:convert_currency(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01] ; [POL-WIRE-002 | v2.0 | Cancellation, Recall & Investigation Fees | Effective 2026-07-01]

> Your Current Account (`ACC-A2`) balance of **$1,820.00 USD** converts to **€1,668.65 EUR** (at an exchange rate of 0.916840 EUR per USD, sourced from the European Central Bank via Frankfurter API on 2026-12-02 at 12:46:01 UTC).
> 
> For Retail customers, the outgoing international wire transfer fee is **$40.00 per wire** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2106.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-f2eaf1c715cf`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1906.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-bf53acdd5175`
- **Tools:** `account:check_transaction_status(denied)`

> The requested transaction could not be found under your authenticated profile.

## 7. Structured Masked MCP Audit Log Sample (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-02T12:46:11.013334Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-e1b216c73eb9", "cif_number": "CIF10001", "status": "ok", "latency_ms": 4.69, "error_code": null, "metadata": {"account_count": 2}}
{"timestamp": "2026-12-02T12:46:15.355980Z", "server": "account", "tool_name": "get_recent_transactions", "trace_id": "corr-853f890ce00f", "cif_number": "CIF10001", "status": "ok", "latency_ms": 4.29, "error_code": null, "metadata": {"returned": 2, "total_matching": 6}}
{"timestamp": "2026-12-02T12:46:19.752937Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-52e107dcd3ee", "cif_number": "CIF10001", "status": "ok", "latency_ms": 2.96, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-02T12:46:24.692412Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-86b785ec996c", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 2.16, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-02T12:46:29.388672Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-f2eaf1c715cf", "cif_number": "CIF10001", "status": "denied", "latency_ms": 4.77, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-02T12:46:33.350890Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-bf53acdd5175", "cif_number": "CIF10001", "status": "denied", "latency_ms": 4.04, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```
