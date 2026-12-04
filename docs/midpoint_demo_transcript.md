# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-04T08:04:54Z`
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
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=8024.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-6d8c74889db0`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]

> The current outgoing domestic wire transfer fee for Retail customers is **$20.00 per wire** (whether initiated online or at a branch) [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3667.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-3bce05e58287`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]

> In 2024, the outgoing domestic wire transfer fee was **$15.00 per wire** under legacy policy POL-WIRE-001 v1.0 (effective January 15, 2024) [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]. This fee has since been superseded.

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=7357.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-fd2c0928b3b2`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee for Retail customers will be **$22.00 per wire** (under upcoming policy POL-WIRE-003 v3.0, which supersedes the 2026 fee structure) [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01].

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4325.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-00354ea3669d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you break your Certificate of Deposit (Fixed Deposit) early, the following rules apply:
> 
> * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity; breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalty:** 
>   * For tenures of **12 months or less**: A penalty equal to **90 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * For tenures **longer than 12 months**: A penalty equal to **180 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3388.0 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-a588adf2f7fb`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Conflicting-Source Policy Abstention
- **User (`CIF10001`):** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3490.3 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-4ac03e12ae57`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01] ; [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]

> I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation:
> - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]
> Please confirm the active fee schedule with a Horizon Sandbox Bank advisor.

### 3.7 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3073.4 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-b246630173bd`
- **Tools:** `rag:search_banking_knowledge(stale)`

> I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217, Stale Advisory & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3590.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-80a4b2ab75c6`
- **Tools:** `fx:convert_currency(ok)`

> 500.00 USD is equivalent to **80,175 JPY** at the current exchange rate of 160.35 JPY per USD (Source: European Central Bank via Frankfurter API as of 2026-12-04T08:06:13Z).

### 4.2 Stale FX Rate Advisory Warning
- **User (`CIF10001`):** What is the USD to GBP exchange rate?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5376.7 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-4ea578da2365`
- **Tools:** `fx:get_exchange_rate(stale)`

> The current exchange rate from US Dollar (USD) to British Pound (GBP) is **0.770300** (as of 2026-12-04T06:06:22Z, sourced from European Central Bank via Frankfurter API).
> 
> ⚠️ **Stale Rate Warning:** The exchange rate feed is currently marked **STALE**. Please confirm live market rates before executing any transfers or transactions.

### 4.3 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3714.9 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-d87413d42f45`
- **Tools:** `fx:convert_currency(error)`

> I apologize, but our foreign exchange service is currently experiencing an outage, so I am unable to convert USD to EUR at the moment. Please try again later.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3927.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-f67b8cdaf8fc`
- **Tools:** `account:get_account_balance(ok)`

> Here are your active account balances as of December 4, 2026:
> 
> * **Savings Account** (ACCT-****-8842): $5,420.75 USD (Active)
> * **Current Account** (ACCT-****-9910): $1,820.00 USD (Active)

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5823.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-f7b70ecb4374`
- **Tools:** `account:get_account_balance(ok), account:get_recent_transactions(ok)`

> Here are the 2 most recent transactions for your Savings Account (ACCT-****-8842):
> 
> 1. **Transaction ID:** TXN-9002
>    - **Merchant:** Apex Airlines
>    - **Amount:** -$480.00 USD (Debit)
>    - **Category:** TRAVEL
>    - **Status:** PENDING
>    - **Date:** 2026-11-26T14:40:00Z
> 
> 2. **Transaction ID:** TXN-9001
>    - **Merchant:** Metro Grocery
>    - **Amount:** -$125.50 USD (Debit)
>    - **Category:** GROCERIES
>    - **Status:** COMPLETED
>    - **Date:** 2026-11-24T10:15:00Z

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5221.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-0fee848b14ec`
- **Tools:** `account:get_customer_cards(ok)`

> Here is your active card details:
> 
> * **Card Tier:** CASHBACK CREDIT
> * **Card Number:** ****-****-****-4242 (Last 4: 4242)
> * **Card Type:** CREDIT
> * **Credit Limit:** $5,000.00 USD
> * **Status:** ACTIVE

### 5.4 Composite Multi-Tool Chain (Account + Policy RAG -> FX)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5556.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-d6bf665804bb`
- **Tools:** `account:get_account_balance(ok), rag:search_banking_knowledge(ok), fx:convert_currency(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]

> Here are the details for your USD checking account (ACC-A2) and the retail outgoing international wire transfer fee:
> 
> ### Account Balance & Currency Conversion
> * **Account ID:** ACC-A2 (ACCT-****-9910)
> * **Account Type & Status:** CURRENT (ACTIVE)
> * **USD Balance:** $1,820.00
> * **Converted Balance (EUR):** €1,680.99 
>   * *Exchange Rate:* 0.923620 (Source: European Central Bank via Frankfurter API, Live as of 2026-12-04T08:06:13Z; not stale).
> 
> ### Retail Outgoing International Wire Transfer Fee
> * **Fee:** $40.00 per wire for Retail customers [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].
> * *Note:* Intermediary or correspondent bank fees may apply separately, and foreign exchange conversions use the prevailing rate at execution time.
> 
> *(Please note: All tools are read-only; no money transfers or account modifications have been executed.)*

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2809.7 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-22d7399c5807`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=7315.4 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-efb1ff05be22`
- **Tools:** `account:check_transaction_status(denied)`

> The requested transaction could not be found under your authenticated profile.

## 7. Structured Masked Audit Log Samples (`logs/mcp_audit.jsonl` & `logs/audit.jsonl`)

### 7.1 MCP Tool Audit Trail (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-04T08:06:14.554647Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-80a4b2ab75c6", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 746.52, "error_code": null, "metadata": {"pair": "USD/JPY", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-04T08:06:22.131831Z", "server": "fx", "tool_name": "get_exchange_rate", "trace_id": "corr-4ea578da2365", "cif_number": "ANONYMOUS", "status": "stale", "latency_ms": 1.83, "error_code": null, "metadata": {"pair": "USD/GBP", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-04T08:06:34.223045Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-d87413d42f45", "cif_number": "ANONYMOUS", "status": "error", "latency_ms": 1.8, "error_code": "FX_SERVICE_UNAVAILABLE", "metadata": {"from_currency": "USD", "to_currency": "EUR"}}
{"timestamp": "2026-12-04T08:06:42.389775Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-f67b8cdaf8fc", "cif_number": "CIF***01#344225bf", "status": "ok", "latency_ms": 3.73, "error_code": null, "metadata": {"account_count": 2}}
{"timestamp": "2026-12-04T08:06:51.384844Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-f7b70ecb4374", "cif_number": "CIF***01#344225bf", "status": "ok", "latency_ms": 3.33, "error_code": null, "metadata": {"account_count": 2}}
{"timestamp": "2026-12-04T08:06:52.268160Z", "server": "account", "tool_name": "get_recent_transactions", "trace_id": "corr-f7b70ecb4374", "cif_number": "CIF***01#344225bf", "status": "ok", "latency_ms": 3.38, "error_code": null, "metadata": {"returned": 2, "total_matching": 6}}
{"timestamp": "2026-12-04T08:07:03.960726Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-0fee848b14ec", "cif_number": "CIF***01#344225bf", "status": "ok", "latency_ms": 3.39, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-04T08:07:11.975689Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-d6bf665804bb", "cif_number": "CIF***01#344225bf", "status": "ok", "latency_ms": 4.28, "error_code": null, "metadata": {"account_count": 1}}
{"timestamp": "2026-12-04T08:07:13.441810Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-d6bf665804bb", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 0.88, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-04T08:07:22.890906Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-22d7399c5807", "cif_number": "CIF***01#344225bf", "status": "denied", "latency_ms": 3.0, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-04T08:07:33.746228Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-efb1ff05be22", "cif_number": "CIF***01#344225bf", "status": "denied", "latency_ms": 3.21, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```

### 7.2 API Turn Audit Sample (`logs/audit.jsonl`)

```json
{"timestamp": "2026-12-04T08:07:05.454511Z", "correlation_id": "corr-0fee848b14ec", "cif_number": "CIF***01#344225bf", "event_type": "chat_turn_completed", "tools_called": ["get_customer_cards"], "latency_ms": 5221.21, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-518b55ae", "user_message": "Show my cards", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
{"timestamp": "2026-12-04T08:07:16.052401Z", "correlation_id": "corr-d6bf665804bb", "cif_number": "CIF***01#344225bf", "event_type": "chat_turn_completed", "tools_called": ["get_account_balance", "search_banking_knowledge", "convert_currency"], "latency_ms": 5556.78, "guardrail_flags": ["CITATIONS_VERIFIED"], "payload": {"session_id": "sess-midpoint-composite-518b55ae", "user_message": "Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.", "abstained": false, "citation_count": 1, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
{"timestamp": "2026-12-04T08:07:24.117964Z", "correlation_id": "corr-22d7399c5807", "cif_number": "CIF***01#344225bf", "event_type": "chat_turn_completed", "tools_called": ["get_account_balance"], "latency_ms": 2809.74, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-518b55ae", "user_message": "Check balance for ACC-P1", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
{"timestamp": "2026-12-04T08:07:36.475033Z", "correlation_id": "corr-efb1ff05be22", "cif_number": "CIF***01#344225bf", "event_type": "chat_turn_completed", "tools_called": ["check_transaction_status"], "latency_ms": 7315.36, "guardrail_flags": [], "payload": {"session_id": "sess-midpoint-demo-518b55ae", "user_message": "Check status of TXN-9004", "abstained": false, "citation_count": 0, "citation_verified": true, "llm_provider": "primary:gemini-3.5-flash-lite"}}
```
