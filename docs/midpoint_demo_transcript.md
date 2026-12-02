# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-02T15:33:53Z`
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
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3992.4 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-15e8cc8eac16`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]

> For Retail customers, the current fee for an outgoing domestic wire transfer (processed either online or at a branch) is **$20.00 per wire** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]. 
> 
> *(Note: Same-day processing cut-off time is 4:00 PM EST on business days, and daily online wire limits for Retail customers are $25,000 per day [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01; POL-WIRE-002 | v2.0 | Cancellation, Recall & Investigation Fees | Effective 2026-07-01]).*

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4506.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-a33102f03dc5`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]

> In 2024, the outgoing domestic wire transfer fee was **$15.00 per wire** under the legacy policy effective January 15, 2024 [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4748.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-8c32b809fd93`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee for Retail customers will be **$22.00 per wire** under the upcoming wire transfer policy [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. 
> 
> *(Note: Premier customers will continue to receive a $0.00 fee waiver, and the same-day domestic wire cut-off time will be extended to 5:00 PM EST starting on that date [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]).*

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3592.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-82fb5eb1b0d0`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you close or break your Fixed Deposit (Certificate of Deposit) before its maturity date:
> 
> * **No Partial Withdrawals:** Partial withdrawals are not permitted before maturity; breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalty:** 
>   * **90 days of simple interest** for tenures of 12 months or less [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * **180 days of simple interest** for tenures longer than 12 months [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Maturity Grace Period:** Note that there is a 10-calendar-day grace period after the maturity date to withdraw funds or change your tenure without penalty; otherwise, the certificate auto-renews for the same term at the prevailing rate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1623.3 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-121c142395ab`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Conflicting-Source Policy Abstention
- **User (`CIF10001`):** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1588.8 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-d8903ba5ba4d`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01] ; [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]

> I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation:
> - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]
> Please confirm the active fee schedule with a Horizon Sandbox Bank advisor.

### 3.7 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1353.4 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-47ff7e16ae9f`
- **Tools:** `rag:search_banking_knowledge(stale)`

> I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217 & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5838.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-0dda5a813a5d`
- **Tools:** `fx:convert_currency(ok)`

> 500.00 USD is equivalent to **80,680 JPY** at the current exchange rate of 161.360000 JPY per USD (sourced from the European Central Bank via Frankfurter API at 2026-12-02T15:34:49Z).

### 4.2 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3559.8 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-adaecc792171`
- **Tools:** `fx:convert_currency(error)`

> I apologize, but our foreign exchange service is currently experiencing a temporary rate provider outage (`FX_SERVICE_UNAVAILABLE`). As a result, I cannot convert 200 USD to EUR at this moment. Please try again later or let me know if you need help with anything else regarding your accounts, policies, or other banking services.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2857.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-48b01b3bf16c`
- **Tools:** `account:get_account_balance(ok)`

> Here are your current account balances:
> 
> * **Savings Account (ACC-A1 | ACCT-****-8842):** $5,420.75 USD (Active)
> * **Current Account (ACC-A2 | ACCT-****-9910):** $1,820.00 USD (Active)
> 
> *(As of December 2, 2026, 15:35:03 UTC)*

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2801.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-f3c56165d51d`
- **Tools:** `account:get_recent_transactions(ok)`

> Here are your most recent transactions for your Savings Account (`ACC-A1`):
> 
> 1. **Apex Airlines**
>    - **Transaction ID:** TXN-9002
>    - **Amount:** -$480.00 USD (DEBIT)
>    - **Category:** TRAVEL
>    - **Status:** PENDING
>    - **Date:** November 26, 2026, 14:40:00 UTC
> 
> 2. **Metro Grocery**
>    - **Transaction ID:** TXN-9001
>    - **Amount:** -$125.50 USD (DEBIT)
>    - **Category:** GROCERIES
>    - **Status:** COMPLETED
>    - **Date:** November 24, 2026, 10:15:00 UTC
> 
> *(Showing 2 of 6 total matching transactions as of December 2, 2026, 15:35:10 UTC)*

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5702.6 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-29caf65ec65d`
- **Tools:** `account:get_customer_cards(ok)`

> Here is your active card:
> 
> * **Cashback Credit Card** (`CRD-101` | `****-****-****-4242`)
>   - **Type:** CREDIT
>   - **Tier:** CASHBACK
>   - **Credit Limit:** $5,000.00 USD
>   - **Status:** ACTIVE
> 
> *(As of December 2, 2026, 15:35:15 UTC)*

### 5.4 Composite Multi-Tool Chain (Account -> FX -> Policy RAG)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3043.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-ef7fe74af913`
- **Tools:** `account:get_account_balance(ok), fx:convert_currency(ok), rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]

> Your USD checking account (**ACC-A2**) has a current active balance of **$1,820.00 USD**.
> 
> Based on the live exchange rate of **0.921150** (sourced from the European Central Bank via Frankfurter API), converting your $1,820.00 USD balance to Euros gives **€1,676.49 EUR** *(note: exchange rates fluctuate and are indicative at the time of conversion)*.
> 
> For **Retail** customers, the outgoing international wire transfer (SWIFT) fee is **$40.00 per wire** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]. Please note that third-party intermediary or beneficiary banks may also deduct separate processing fees outside of Horizon Sandbox Bank's control [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1937.4 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-30a7911ee61d`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2806.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-43bf8acf8bbf`
- **Tools:** `account:check_transaction_status(denied)`

> The requested transaction could not be found under your authenticated profile.

## 7. Structured Masked MCP Audit Log Sample (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-02T15:35:10.101737Z", "server": "account", "tool_name": "get_recent_transactions", "trace_id": "corr-f3c56165d51d", "cif_number": "CIF10001", "status": "ok", "latency_ms": 6.31, "error_code": null, "metadata": {"returned": 2, "total_matching": 6}}
{"timestamp": "2026-12-02T15:35:15.228035Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-29caf65ec65d", "cif_number": "CIF10001", "status": "ok", "latency_ms": 2.97, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-02T15:35:24.673976Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-ef7fe74af913", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 2.22, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-02T15:35:24.677697Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-ef7fe74af913", "cif_number": "CIF10001", "status": "ok", "latency_ms": 6.71, "error_code": null, "metadata": {"account_count": 1}}
{"timestamp": "2026-12-02T15:35:30.225380Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-30a7911ee61d", "cif_number": "CIF10001", "status": "denied", "latency_ms": 6.06, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-02T15:35:36.025788Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-43bf8acf8bbf", "cif_number": "CIF10001", "status": "denied", "latency_ms": 6.05, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```
