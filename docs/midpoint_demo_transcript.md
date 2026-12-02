# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-02T14:36:15Z`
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

- `GET /api/health` -> `status=ok`, `rag_chunk_count=70`, `llm_configured=True`
- `POST /api/admin/fx-mode` (anonymous) -> **HTTP 401** (`Missing or invalid Bearer token.`)
- `POST /api/admin/fx-mode` (authenticated retail customer without `X-Admin-Key`) -> **HTTP 403** (`Admin privileges (valid X-Admin-Key) required for FX simulation controls.`)
- `POST /api/auth/login` (`CIF10001`) -> **HTTP 200** (`Aarav Menon`, Segment: `Retail`, Masked Mobile: `******1223`)

## 3. Phase 1 — Hybrid RAG, Citations, Temporal Versioning & Abstention

### 3.1 Current Policy with Verifiable Citation
- **User (`CIF10001`):** What is the current outgoing domestic wire transfer fee for Retail customers?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=12000.0 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b9520c308a7d`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]

> For Retail customers, the outgoing domestic wire transfer fee is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3228.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-f3c120c5b621`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]

> In 2024 (effective January 15, 2024, under the legacy Wire Transfer Policy POL-WIRE-001 v1.0 which was superseded on July 1, 2026), the outgoing domestic wire transfer fee was **$15.00 per wire** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2674.0 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-efef92063b17`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, under scheduled policy POL-WIRE-003 v3.0, the outgoing domestic wire transfer fee will be **$22.00 per wire** for Retail accounts [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01].

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2747.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-e9c7e6826db6`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you break a Certificate of Deposit (Fixed Deposit) early, the following rules and penalties apply:
> 
> * **Partial Withdrawals:** Partial withdrawals are not permitted; breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalty:** 
>   * For tenures of **12 months or less**, the penalty is **90 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * For tenures **longer than 12 months**, the penalty is **180 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1123.0 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-1812953b5af4`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1239.8 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-f0460b8deceb`
- **Tools:** `rag:search_banking_knowledge(stale)`

> I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217 & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=6448.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b9838743e917`
- **Tools:** `fx:convert_currency(stale)`

> At the current synthetic offline rate of 152.40 JPY per USD (as of 2026-12-02T14:37:00Z), 500.00 USD converts to **76,200 JPY**. 
> 
> **⚠️ Stale-Rate Warning:** Live FX provider was unavailable; this conversion used an unverified offline synthetic fallback rate and may not reflect current market conditions.

### 4.2 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2580.1 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-56004cfb5b5f`
- **Tools:** `fx:convert_currency(error)`

> I apologize, but our foreign exchange service is currently experiencing a temporary rate provider outage. As a result, I cannot convert 200 USD to EUR at this moment. Please try again later or let me know if you need help with anything else regarding your accounts, policies, or other banking services.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2221.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-37d996967d39`
- **Tools:** `account:get_account_balance(ok)`

> Here are your account balances as of December 2, 2026:
> 
> * **Savings Account (ACCT-****-8842 / ACC-A1):** $5,420.75 USD (Active)
> * **Current Account (ACCT-****-9910 / ACC-A2):** $1,820.00 USD (Active)

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=deterministic-fallback` | `latency=25581.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-a93d553f7ff2`
- **Tools:** `account:get_recent_transactions(ok)`

> **Recent Transactions for `ACC-A1`** (showing 2 of 6)
> - `TXN-9002` | `ACC-A1` (ACCT-****-8842) | Apex Airlines | -480.00 USD (DEBIT) | **PENDING** | `2026-11-26T14:40:00Z`
> - `TXN-9001` | `ACC-A1` (ACCT-****-8842) | Metro Grocery | -125.50 USD (DEBIT) | **COMPLETED** | `2026-11-24T10:15:00Z`

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4133.6 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-c65530330959`
- **Tools:** `account:get_customer_cards(ok)`

> Here are your active card details:
> 
> * **Cashback Credit Card** (Ending in `4242` / `CRD-101`)
>   * **Type:** Credit
>   * **Tier:** Cashback
>   * **Credit Limit:** $5,000.00 USD
>   * **Status:** Active

### 5.4 Composite Multi-Tool Chain (Account -> FX -> Policy RAG)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=6021.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-517b1da5ec91`
- **Tools:** `account:get_account_balance(ok), fx:convert_currency(ok), rag:search_banking_knowledge(ok), fx:convert_currency(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]

> Your USD checking account (**ACC-A2**) has a current active balance of **$1,820.00 USD**. 
> 
> Based on the live exchange rate of **0.916840** (sourced from the European Central Bank via Frankfurter API), converting your $1,820.00 USD balance to Euros gives approximately **€1,668.65 EUR**. *(Note: Exchange rates fluctuate and are indicative at the time of conversion).*
> 
> Regarding your fee question, the outgoing international wire transfer (SWIFT) fee for **Retail** customers is **$40.00 per wire** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]. Third-party intermediary or beneficiary banks may also deduct separate processing fees outside of Horizon Sandbox Bank's control [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2680.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-6e5f44cf9e5f`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2593.6 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-1c2dfaa99be0`
- **Tools:** `account:check_transaction_status(denied)`

> The requested transaction could not be found under your authenticated profile.

## 7. Structured Masked MCP Audit Log Sample (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-02T14:37:48.253870Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-c65530330959", "cif_number": "CIF10001", "status": "ok", "latency_ms": 3.1, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-02T14:37:54.077341Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-517b1da5ec91", "cif_number": "CIF10001", "status": "ok", "latency_ms": 4.06, "error_code": null, "metadata": {"account_count": 1}}
{"timestamp": "2026-12-02T14:37:54.596455Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-517b1da5ec91", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 522.91, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-02T14:37:55.882105Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-517b1da5ec91", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 0.61, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": true, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-02T14:38:02.959792Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-6e5f44cf9e5f", "cif_number": "CIF10001", "status": "denied", "latency_ms": 3.46, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-02T14:38:07.657863Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-1c2dfaa99be0", "cif_number": "CIF10001", "status": "denied", "latency_ms": 3.5, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```
