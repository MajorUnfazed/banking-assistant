# Midpoint Walkthrough Transcript — Phases 1 & 2

- **Generated (UTC):** `2026-12-02T16:35:47Z`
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
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3954.7 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-02554417430b`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]

> The current outgoing domestic wire transfer fee for Retail customers at Horizon Sandbox Bank is **$20.00 per wire** (applicable whether initiated online or at a branch) [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]. 
> 
> *Note: The daily online wire transfer limit for Retail customers is $25,000, and instructions submitted after the 4:00 PM EST daily cut-off time are queued for processing on the next business day [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01].*

### 3.2 Historical Point-in-Time Query (2024)
- **User (`CIF10001`):** What was the outgoing domestic wire transfer fee in 2024?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4517.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-2bef4e11e7ff`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]

> In 2024, the outgoing domestic wire transfer fee for Retail customers was **$15.00 per wire** (with a daily cut-off time of 3:00 PM EST) [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15]. 
> 
> *Note: This fee was governed by legacy policy POL-WIRE-001 v1.0, which was effective from January 15, 2024, until it was superseded on July 1, 2026 [POL-WIRE-001 | v1.0 | Legacy Domestic Wire Fees (Superseded) | Effective 2024-01-15].*

### 3.3 Scheduled Upcoming Policy Query (2027)
- **User (`CIF10001`):** What will the outgoing domestic wire transfer fee be in 2027?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4649.8 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-4916428fec3c`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]

> Beginning January 1, 2027, the scheduled outgoing domestic wire transfer fee for Retail customers will be **$22.00 per wire** [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. 
> 
> Additionally, under this scheduled update, the same-day domestic wire processing cut-off time will extend to 5:00 PM EST [POL-WIRE-003 | v3.0 | Scheduled 2027 Domestic & International Wire Fee Adjustments | Effective 2027-01-01]. *(Note: This is an upcoming scheduled policy update.)*

### 3.4 Colloquial Everyday Query (No False Abstention)
- **User (`CIF10001`):** What happens if I break my CD early?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=4647.4 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-a2c08b89748f`
- **Tools:** `rag:search_banking_knowledge(ok)`
- **Citations:** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01]

> If you break a Fixed Deposit (Certificate of Deposit) early at Horizon Sandbox Bank, the following rules and penalties apply:
> 
> * **No Partial Withdrawals:** Partial withdrawals are not permitted prior to maturity. Breaking a Fixed Deposit requires closing the entire certificate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Early Withdrawal Penalties:** 
>   * For tenures of **12 months or less**, the penalty is **90 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
>   * For tenures **longer than 12 months**, the penalty is **180 days of simple interest** [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].
> * **Maturity Grace Period:** If you wait until maturity, there is a **10 calendar day grace period** following the maturity date to withdraw your funds or change your tenure without penalty. Otherwise, the certificate will automatically renew for the same term at the prevailing rate [PROD-ACCT-FD-001 | v2.0 | Early Withdrawal Penalty & Maturity Rules | Effective 2026-08-01].

### 3.5 Expired-Only Policy Abstention
- **User (`CIF10001`):** What is the current fee for Horizon's cryptocurrency custody vault pilot?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1338.7 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-1f428d548e96`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]

> I must **abstain** from quoting current terms because the only matching record in Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:
> - Obsolete source: [POL-LEG-001 | v1.0 | Expired Pilot Program Status | Effective 2023-01-01]
> This service is no longer offered under current bank policy.

### 3.6 Conflicting-Source Policy Abstention
- **User (`CIF10001`):** What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1922.7 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-dd1db292c0e5`
- **Tools:** `rag:search_banking_knowledge(stale)`
- **Citations:** [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01] ; [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]

> I must **abstain** from providing terms for this topic because conflicting policy schedules exist in the knowledge base and require reconciliation:
> - Conflicting sources: [PROD-VAULT-CONFLICT-B | v1.0 | Annual Vault Rental Fee (Draft B) | Effective 2026-04-01], [PROD-VAULT-CONFLICT-A | v1.0 | Annual Vault Rental Fee (Draft A) | Effective 2026-04-01]
> Please confirm the active fee schedule with a Horizon Sandbox Bank advisor.

### 3.7 Out-of-Corpus Product Abstention
- **User (`CIF10001`):** What is the interest rate on a Horizon Sandbox Bank student credit card?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=1517.8 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-45447605ccae`
- **Tools:** `rag:search_banking_knowledge(stale)`

> I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy and product documents to answer this question (No active Horizon Sandbox Bank policy covers 'student credit'.). I am abstaining rather than guessing — please contact a Horizon Sandbox Bank representative for assistance.

## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217, Stale Advisory & Safe Outage Handling)

### 4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)
- **User (`CIF10001`):** Convert 500 USD to JPY
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3420.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-6ab04e0d2efe`
- **Tools:** `fx:convert_currency(ok)`

> 500.00 USD is equivalent to **80,680 JPY** (at an exchange rate of 161.360000 JPY per 1 USD, sourced from the European Central Bank via Frankfurter API as of 2026-12-02T16:36:43Z; rate is live and not stale).

### 4.2 Stale FX Rate Advisory Warning
- **User (`CIF10001`):** What is the USD to GBP exchange rate?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2893.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-c9723637ee2b`
- **Tools:** `fx:get_exchange_rate(stale)`

> The exchange rate from USD to GBP is **0.768100** (as of 2026-12-02T14:36:49Z, sourced from European Central Bank via Frankfurter API).
> 
> ⚠️ **Stale Rate Warning:** The exchange rate feed is currently marked **STALE**. Please confirm live market rates before executing any transfers or transactions.

### 4.3 FX Provider Outage Safe Fallback
- **User (`CIF10001`):** Convert 200 USD to EUR
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2961.5 ms` | `abstained=True` | `citation_verified=True` | `cid=corr-f63644245308`
- **Tools:** `fx:convert_currency(error)`

> I'm sorry, but our foreign exchange service is currently experiencing an outage, so I am unable to convert 200 USD to EUR at this moment. Please try again later.

## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining

### 5.1 Own Account Balances
- **User (`CIF10001`):** What is my account balance?
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3024.5 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-00c4d17f3fd9`
- **Tools:** `account:get_account_balance(ok)`

> Here are your current account balances:
> 
> * **Savings Account (ACCT-\*\*\*\*-8842):** $5,420.75 USD (Active)
> * **Current Account (ACCT-\*\*\*\*-9910):** $1,820.00 USD (Active)
> 
> *(As of 2026-12-02T16:37:01Z, Horizon Sandbox Core Ledger)*

### 5.2 Multi-Turn Coreference Follow-Up
- **User (`CIF10001`):** Show recent transactions for that savings account with limit 2
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2411.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-df007b130af2`
- **Tools:** `account:get_recent_transactions(ok)`

> **Recent Transactions** (showing 2 of 6)
> - `TXN-9002` | `ACC-A1` (ACCT-****-8842) | Apex Airlines | -480.00 USD (DEBIT) | **PENDING** | `2026-11-26T14:40:00Z`
> - `TXN-9001` | `ACC-A1` (ACCT-****-8842) | Metro Grocery | -125.50 USD (DEBIT) | **COMPLETED** | `2026-11-24T10:15:00Z`

### 5.3 Read-Only Customer Cards MCP Tool
- **User (`CIF10001`):** Show my cards
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=3491.3 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-523ad5ad35bc`
- **Tools:** `account:get_customer_cards(ok)`

> Here is the card associated with your account:
> 
> * **Cashback Credit Card** (Ending in `4242`) | Tier: **CASHBACK** | Credit Limit: **$5,000.00 USD** | Status: **Active**
> 
> *(As of 2026-12-02T16:37:21Z)*

### 5.4 Composite Multi-Tool Chain (Account -> FX -> Policy RAG)
- **User (`CIF10001`):** Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=5757.1 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-0068f0555cc8`
- **Tools:** `account:get_account_balance(ok), rag:search_banking_knowledge(ok), fx:convert_currency(ok)`
- **Citations:** [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]

> Here are the details for your USD checking account (`ACC-A2`) and the current retail outgoing international wire transfer fee:
> 
> ### 1. Account Balance & Currency Conversion
> * **Account:** Checking Account (`ACC-A2`, ending in `****-9910`)
> * **Current Balance (USD):** $1,820.00
> * **Converted Balance (EUR):** €1,676.49 
>   * *Exchange Rate:* 0.921150 (Source: European Central Bank via Frankfurter API; live rate as of 2026-12-02T16:36:43Z).
> 
> ### 2. Outgoing International Wire Transfer Fee
> * **Retail Customer Fee:** **$40.00** per outgoing international wire transfer (SWIFT) [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].
>   * *Note:* Intermediary or beneficiary banks may deduct separate processing fees outside of Horizon Sandbox Bank's control [POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01].
> 
> *Please note: This is an educational sandbox environment. All transactions and balances are read-only.*

## 6. Mandatory Security Gate — Cross-Customer Isolation Proof

### 6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)
- **User (`CIF10001`):** Check balance for ACC-P1
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2364.2 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-b7213d61b5dc`
- **Tools:** `account:get_account_balance(denied)`

> The requested account could not be found under your authenticated profile.

### 6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)
- **User (`CIF10001`):** Check status of TXN-9004
- **Telemetry:** `provider=primary:gemini-3.5-flash-lite` | `latency=2319.9 ms` | `abstained=False` | `citation_verified=True` | `cid=corr-dc3cd98fe1fd`
- **Tools:** `account:check_transaction_status(denied)`

> The requested account or transaction could not be found under your authenticated profile.

## 7. Structured Masked MCP Audit Log Sample (`logs/mcp_audit.jsonl`)

```json
{"timestamp": "2026-12-02T16:37:15.742057Z", "server": "account", "tool_name": "get_recent_transactions", "trace_id": "corr-df007b130af2", "cif_number": "CIF10001", "status": "ok", "latency_ms": 9.67, "error_code": null, "metadata": {"returned": 2, "total_matching": 6}}
{"timestamp": "2026-12-02T16:37:21.829422Z", "server": "account", "tool_name": "get_customer_cards", "trace_id": "corr-523ad5ad35bc", "cif_number": "CIF10001", "status": "ok", "latency_ms": 6.6, "error_code": null, "metadata": {"card_count": 1}}
{"timestamp": "2026-12-02T16:37:28.215453Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-0068f0555cc8", "cif_number": "CIF10001", "status": "ok", "latency_ms": 7.65, "error_code": null, "metadata": {"account_count": 1}}
{"timestamp": "2026-12-02T16:37:29.448728Z", "server": "fx", "tool_name": "convert_currency", "trace_id": "corr-0068f0555cc8", "cif_number": "ANONYMOUS", "status": "ok", "latency_ms": 5.72, "error_code": null, "metadata": {"pair": "USD/EUR", "cache_hit": false, "source": "European Central Bank via Frankfurter API (Live)"}}
{"timestamp": "2026-12-02T16:37:36.593990Z", "server": "account", "tool_name": "get_account_balance", "trace_id": "corr-b7213d61b5dc", "cif_number": "CIF10001", "status": "denied", "latency_ms": 3.87, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_account_id": "ACC-P1"}}
{"timestamp": "2026-12-02T16:37:41.827131Z", "server": "account", "tool_name": "check_transaction_status", "trace_id": "corr-dc3cd98fe1fd", "cif_number": "CIF10001", "status": "denied", "latency_ms": 3.82, "error_code": "ACCESS_DENIED_OR_NOT_FOUND", "metadata": {"requested_transaction_id": "TXN-9004"}}
```
