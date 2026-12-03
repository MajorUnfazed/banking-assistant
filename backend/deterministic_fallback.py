"""Deterministic fallback orchestrator supporting real MCP tools, composite multi-tool chains, and RAG."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

from backend.guardrails import sanitize_retrieved_text
from backend.mcp_client import MCPToolResult
from rag.retriever import RetrievalResult

_KNOWN_CURRENCIES = r"(USD|EUR|GBP|INR|JPY|CAD|AUD|SGD|CHF|AED|XYZ|BTC|ZZZ)"
_ANY_ISO_CODE = r"([A-Za-z]{3})"
_NON_CURRENCY_3 = frozenset({"THE", "FOR", "AND", "NOT", "CAN", "HOW", "ARE", "YOU", "OUR", "ALL", "ANY", "NEW", "OLD", "FEE", "APR", "APY", "ATM", "POS", "KYC", "NRI", "NRE", "NRO", "MAB", "LTV", "EMI"})
_CONVERT_RE = re.compile(
    rf"(?i)(?:convert|change|exchange|how\s+much\s+is)\s+\$?(-?[\d,]+(?:\.\d+)?)\s*{_ANY_ISO_CODE}\s+(?:to|into|in)\s+{_ANY_ISO_CODE}\b"
)
_CONVERT_BALANCE_TO_RE = re.compile(
    rf"(?i)convert\s+(?:my|that|the)\s+.*?(?:balance|account|savings|checking|current|ACC-[A-Z0-9]+).*?\b(?:to|into)\s+{_ANY_ISO_CODE}\b"
)
_CONVERT_BALANCE_IN_RE = re.compile(
    rf"(?i)convert\s+(?:my|that|the)\s+.*?(?:balance|account|savings|checking|current|ACC-[A-Z0-9]+).*?\bin\s+{_ANY_ISO_CODE}\b"
)
_COMPANION_POLICY_KEYWORDS: tuple[str, ...] = (
    "policy",
    "fee",
    "wire",
    "limit",
    "dispute",
    "charge",
    "interest rate",
    "apy",
    "apr",
)
_RATE_RE = re.compile(
    rf"(?i)(?:exchange\s+rate|fx\s+rate|rate)\s+(?:for|from|between)?\s*{_ANY_ISO_CODE}\s*(?:to|/|and|-)\s*{_ANY_ISO_CODE}\b"
)
_PAIR_ONLY_RE = re.compile(rf"(?i)\b{_KNOWN_CURRENCIES}\s*(?:to|/)\s*{_KNOWN_CURRENCIES}\b")
_ACCOUNT_ID_RE = re.compile(r"\b(ACC-[A-Z0-9]+)\b", re.IGNORECASE)
_TXN_ID_RE = re.compile(r"\b(TXN-\d+)\b", re.IGNORECASE)
_TXN_LIMIT_RE = re.compile(r"(?i)(?:\blast|\brecent|\btop|\blimit(?:\s+of)?)\s+(\d{1,3})\b")


def format_abstained_answer(rag_res: RetrievalResult) -> str:
    """Build a clear, grounded abstention message for missing, expired, or conflicting policy evidence."""
    if rag_res.abstain_reason == "CONFLICTING_SOURCES":
        cited_conflicts = ", ".join(c.citation for c in rag_res.obsolete_chunks)
        return (
            "I must **abstain** from providing terms for this topic because conflicting policy "
            "schedules exist in the knowledge base and require reconciliation:\n"
            f"- Conflicting sources: {cited_conflicts}\n"
            "Please confirm the active fee schedule with a Horizon Sandbox Bank advisor."
        )
    if rag_res.abstain_reason == "OBSOLETE_SOURCE_ONLY":
        cited_obs = ", ".join(c.citation for c in rag_res.obsolete_chunks)
        return (
            "I must **abstain** from quoting current terms because the only matching record in "
            "Horizon Sandbox Bank's knowledge base is **expired/obsolete** and has no active replacement:\n"
            f"- Obsolete source: {cited_obs}\n"
            "This service is no longer offered under current bank policy."
        )
    detail = f" ({rag_res.superseded_notice})" if rag_res.superseded_notice else ""
    return (
        f"I do not have sufficient verified evidence in Horizon Sandbox Bank's active public policy "
        f"and product documents to answer this question{detail}. I am abstaining rather than guessing — "
        "please contact a Horizon Sandbox Bank representative for assistance."
    )


def _sanitize_validation_message(raw_msg: str | None) -> str:
    """Strip Pydantic error internals and URLs from validation errors shown to users."""
    if not raw_msg:
        return "Please verify the provided input parameters."
    cleaned = re.sub(r"\s*\[type=[^\]]+\]", "", raw_msg)
    cleaned = re.sub(r"\s*For further information visit https?://\S+", "", cleaned)
    parts = [ln.strip() for ln in cleaned.splitlines() if ln.strip() and not ln.strip().isdigit()]
    if parts and "validation error" in parts[0].lower():
        parts = parts[1:] or parts
    summary = " — ".join(parts[:3]).strip()
    return summary or "Please verify the provided input parameters."


def format_account_error(res: MCPToolResult, subject: str) -> str:
    """Format Account MCP errors accurately without conflating crashes or invalid params with access denial."""
    if res.error_code == "INVALID_PARAMS":
        safe_detail = _sanitize_validation_message(res.error_message)
        return f"Invalid request parameters while checking {subject}: {safe_detail}"
    if res.error_code == "ACCOUNT_SERVICE_UNAVAILABLE":
        return (
            f"The Account service is temporarily unavailable while checking {subject}. "
            "Please retry shortly."
        )
    if res.error_code == "UNAUTHORIZED":
        return "Your session could not be verified by the Account service. Please sign in again."
    return (
        f"I could not find or access the requested {subject} under your authenticated profile "
        "(ACCESS_DENIED_OR_NOT_FOUND). For security, I can only access accounts and records "
        "belonging to your signed-in customer session."
    )


def resolve_followup_account_id(
    user_message: str,
    history: list[dict[str, str]],
) -> str | None:
    """Resolve an explicit or coreferential account ID (`my savings`, `that account`, `NRE`) from history."""
    explicit = _ACCOUNT_ID_RE.search(user_message)
    if explicit:
        return explicit.group(1).upper()

    msg_lower = user_message.lower()
    wants_savings = "savings" in msg_lower
    wants_current = "current" in msg_lower or "checking" in msg_lower
    wants_nre = "nre" in msg_lower
    wants_that = any(
        p in msg_lower for p in ("that account", "that savings", "that current", "same account", "the second one")
    )

    if not (wants_savings or wants_current or wants_nre or wants_that):
        return None

    for turn in reversed(history[-8:]):
        content = turn.get("content", "")
        for line in content.splitlines():
            m = _ACCOUNT_ID_RE.search(line)
            if not m:
                continue
            acct_id = m.group(1).upper()
            line_lower = line.lower()
            if wants_nre and "nre" in line_lower:
                return acct_id
            if wants_savings and "savings" in line_lower:
                return acct_id
            if wants_current and ("current" in line_lower or "checking" in line_lower):
                return acct_id
        ids = _ACCOUNT_ID_RE.findall(content)
        if ids:
            if "second one" in msg_lower and len(ids) >= 2:
                return ids[1].upper()
            if wants_that and not wants_savings and not wants_current and not wants_nre:
                return ids[0].upper()
    return None


def _render_rag_sections(rag_res: RetrievalResult, *, max_chunks: int | None = None) -> str:
    """Render grounded RAG chunks deduplicated by `chunk_id` (preserving split chunks & comparisons)."""
    lines: list[str] = []
    if rag_res.superseded_notice:
        lines.append(f"**Version / Temporal Notice:** {rag_res.superseded_notice}\n")

    limit = max_chunks if max_chunks is not None else len(rag_res.chunks)
    seen_chunk_ids: set[str] = set()
    for chunk in rag_res.chunks[:limit]:
        if chunk.chunk_id in seen_chunk_ids:
            continue
        seen_chunk_ids.add(chunk.chunk_id)
        safe_body, _ = sanitize_retrieved_text(chunk.text)
        body_lines = safe_body.splitlines()
        cleaned_body = "\n".join(body_lines[1:]).strip() if len(body_lines) > 1 else safe_body
        lines.append(f"**{chunk.product_name} — {chunk.section}** {chunk.citation}\n{cleaned_body}")
    return "\n\n".join(lines)


async def _handle_composite_balance_conversion(
    *,
    msg: str,
    msg_lower: str,
    target_ccy: str,
    cif_number: str,
    history: list[dict[str, str]],
    correlation_id: str,
    customer_context: dict[str, Any] | None,
    run_rag_fn: Callable[..., tuple[RetrievalResult, str]],
    run_mcp_fn: Callable[..., Awaitable[tuple[MCPToolResult, str]]],
    citations: list[dict[str, Any]],
    tool_events: list[dict[str, Any]],
    flags: list[str],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], bool, list[str]]:
    """Execute composite Account -> FX (-> optional companion RAG) workflow."""
    resolved_acct = resolve_followup_account_id(msg, history)
    bal_args = {"account_id": resolved_acct} if resolved_acct else {}
    bal_res, _ = await run_mcp_fn("get_account_balance", bal_args, cif_number, correlation_id, tool_events)
    sections: list[str] = []
    if not bal_res.ok or not bal_res.data:
        sections.append(format_account_error(bal_res, "account balance"))
    else:
        accts = bal_res.data.get("accounts") or []
        requested_type: str | None = None
        if "checking" in msg_lower or "current" in msg_lower:
            requested_type = "CURRENT"
        elif "nre" in msg_lower:
            requested_type = "NRE_SAVINGS"
        elif "fixed deposit" in msg_lower or re.search(r"\bfd\b", msg_lower):
            requested_type = "FIXED_DEPOSIT"
        elif "savings" in msg_lower:
            requested_type = "SAVINGS"

        explicit_acct_in_msg = bool(_ACCOUNT_ID_RE.search(msg))
        chosen = None
        if resolved_acct:
            candidate = next((a for a in accts if a["account_id"].upper() == resolved_acct), None)
            if candidate is not None and (
                explicit_acct_in_msg
                or requested_type is None
                or candidate["account_type"] == requested_type
                or (requested_type == "SAVINGS" and "SAVINGS" in candidate["account_type"])
            ):
                chosen = candidate
        if chosen is None:
            if requested_type == "SAVINGS":
                chosen = next((a for a in accts if "SAVINGS" in a["account_type"]), None)
            elif requested_type is not None:
                chosen = next((a for a in accts if a["account_type"] == requested_type), None)
        if chosen is None and resolved_acct is None and requested_type is None and accts:
            chosen = accts[0]

        if chosen:
            sections.append(
                f"**Account Balance ({chosen['account_id']} — {chosen['account_type']}, "
                f"{chosen['masked_account_number']}):** {chosen['currency']} {chosen['balance']} "
                f"*(Status: {chosen['status']})*"
            )
            fx_res, _ = await run_mcp_fn(
                "convert_currency",
                {
                    "amount": chosen["balance"],
                    "from_currency": chosen["currency"],
                    "to_currency": target_ccy,
                },
                cif_number,
                correlation_id,
                tool_events,
            )
            if fx_res.ok and fx_res.data:
                d = fx_res.data
                warn = f"\n> **Warning:** {d['warning']}" if d.get("is_stale") and d.get("warning") else ""
                sections.append(
                    f"**Currency Conversion:** {d['original_amount']} {d['from_currency']} = "
                    f"**{d['converted_amount']} {d['to_currency']}** "
                    f"(Rate: `1 {d['from_currency']} = {d['rate']} {d['to_currency']}`, "
                    f"Source: {d['source']}, Timestamp: `{d['timestamp']}`){warn}"
                )
            else:
                sections.append(f"**Currency Conversion:** Unavailable ({fx_res.error_code}).")
        elif requested_type is not None:
            type_label = "CURRENT (checking)" if requested_type == "CURRENT" else requested_type
            if accts:
                acct_lines = "\n".join(
                    f"- `{a['account_id']}` ({a['account_type']}, {a['masked_account_number']}): "
                    f"**{a['currency']} {a['balance']}** *(Status: {a['status']})*"
                    for a in accts
                )
                sections.append(
                    f"You do not have a **{type_label}** account on file under your profile, so I did not "
                    f"run a currency conversion.\n\n**Your available accounts:**\n{acct_lines}\n\n"
                    "Please let me know which of these accounts you would like converted."
                )
            else:
                sections.append(
                    f"You do not have a **{type_label}** account or any open accounts on file to convert."
                )
        else:
            sections.append("No eligible accounts were found under your authenticated profile.")

    if any(kw in msg_lower for kw in _COMPANION_POLICY_KEYWORDS):
        comp_obsolete: list[dict[str, Any]] = []
        rag_res, _ = await asyncio.to_thread(
            run_rag_fn,
            msg,
            None,
            citations,
            tool_events,
            flags,
            customer_context=customer_context,
            obsolete_citations_out=comp_obsolete,
        )
        if not rag_res.abstain:
            sections.append(_render_rag_sections(rag_res, max_chunks=3))
        else:
            sections.append(f"**Policy Inquiry:** {format_abstained_answer(rag_res)}")
    return "\n\n".join(sections), citations, tool_events, False, flags


async def _handle_fx_intent(
    *,
    msg: str,
    msg_lower: str,
    cif_number: str,
    correlation_id: str,
    run_mcp_fn: Callable[..., Awaitable[tuple[MCPToolResult, str]]],
    citations: list[dict[str, Any]],
    tool_events: list[dict[str, Any]],
    flags: list[str],
    customer_context: dict[str, Any] | None = None,
    run_rag_fn: Callable[..., tuple[RetrievalResult, str]] | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], bool, list[str]] | None:
    """Route supported-currencies, explicit conversion, and FX pair rate queries."""
    if any(p in msg_lower for p in ("supported currenc", "which currencies", "list currencies", "available currencies")):
        res, _ = await run_mcp_fn("list_supported_currencies", {}, cif_number, correlation_id, tool_events)
        if res.ok and res.data:
            codes = ", ".join(item["code"] for item in res.data.get("currencies", []))
            return (
                f"**Supported FX Currencies ({res.data.get('count', 0)}):** {codes}\n"
                f"- Source: {res.data.get('source', 'FX MCP')}",
                citations,
                tool_events,
                False,
                flags,
            )

    conv_match = _CONVERT_RE.search(msg)
    if (
        conv_match
        and conv_match.group(2).upper() not in _NON_CURRENCY_3
        and conv_match.group(3).upper() not in _NON_CURRENCY_3
    ):
        amount_str = conv_match.group(1).replace(",", "")
        from_ccy = conv_match.group(2).upper()
        to_ccy = conv_match.group(3).upper()
        res, _ = await run_mcp_fn(
            "convert_currency",
            {"amount": amount_str, "from_currency": from_ccy, "to_currency": to_ccy},
            cif_number,
            correlation_id,
            tool_events,
        )
        if not res.ok or res.data is None:
            if res.error_code == "FX_SERVICE_UNAVAILABLE":
                return (
                    "The FX rate service is temporarily unavailable due to a provider outage. "
                    "I cannot calculate a verified conversion right now without guessing an exchange rate — "
                    "please retry shortly.",
                    citations,
                    tool_events,
                    True,
                    flags,
                )
            return (
                f"I could not complete that currency conversion ({res.error_code}): {res.error_message}",
                citations,
                tool_events,
                False,
                flags,
            )
        d = res.data
        stale_banner = (
            f"\n\n> **Stale Rate Warning:** {d['warning']}"
            if d.get("is_stale") and d.get("warning")
            else ""
        )
        answer_text = (
            f"**Currency Conversion Result**\n"
            f"- Converted: **{d['original_amount']} {d['from_currency']} = {d['converted_amount']} {d['to_currency']}**\n"
            f"- Exchange Rate: `1 {d['from_currency']} = {d['rate']} {d['to_currency']}`\n"
            f"- Source: {d['source']}\n"
            f"- Rate Timestamp (UTC): `{d['timestamp']}` (cache hit: `{d['cache_hit']}`){stale_banner}"
        )
        if run_rag_fn is not None and any(kw in msg_lower for kw in _COMPANION_POLICY_KEYWORDS):
            comp_obsolete: list[dict[str, Any]] = []
            rag_res, _ = await asyncio.to_thread(
                run_rag_fn,
                msg,
                None,
                citations,
                tool_events,
                flags,
                customer_context=customer_context,
                obsolete_citations_out=comp_obsolete,
            )
            if not rag_res.abstain:
                answer_text += "\n\n" + _render_rag_sections(rag_res, max_chunks=3)
            else:
                answer_text += f"\n\n**Policy Inquiry:** {format_abstained_answer(rag_res)}"
        return answer_text, citations, tool_events, False, flags

    rate_match = _RATE_RE.search(msg) or (
        _PAIR_ONLY_RE.search(msg)
        if any(k in msg_lower for k in ("rate", "fx", "currency", "exchange", "convert"))
        else None
    )
    if (
        rate_match
        and rate_match.group(1).upper() not in _NON_CURRENCY_3
        and rate_match.group(2).upper() not in _NON_CURRENCY_3
    ):
        base_ccy = rate_match.group(1).upper()
        target_ccy = rate_match.group(2).upper()
        res, _ = await run_mcp_fn(
            "get_exchange_rate",
            {"base_currency": base_ccy, "target_currency": target_ccy},
            cif_number,
            correlation_id,
            tool_events,
        )
        if not res.ok or res.data is None:
            if res.error_code == "FX_SERVICE_UNAVAILABLE":
                return (
                    "The FX rate service is currently experiencing an outage. "
                    "To avoid quoting an unverified exchange rate, please try again once the FX feed recovers.",
                    citations,
                    tool_events,
                    True,
                    flags,
                )
            return (
                f"I could not retrieve that exchange rate ({res.error_code}): {res.error_message}",
                citations,
                tool_events,
                False,
                flags,
            )
        d = res.data
        stale_banner = (
            f"\n\n> **Stale Rate Warning:** {d['warning']}"
            if d.get("is_stale") and d.get("warning")
            else ""
        )
        answer_text = (
            f"**Exchange Rate ({d['base_currency']} -> {d['target_currency']})**\n"
            f"- Rate: `1 {d['base_currency']} = {d['rate']} {d['target_currency']}`\n"
            f"- Source: {d['source']}\n"
            f"- Timestamp (UTC): `{d['timestamp']}` (cache hit: `{d['cache_hit']}`){stale_banner}"
        )
        if run_rag_fn is not None and any(kw in msg_lower for kw in _COMPANION_POLICY_KEYWORDS):
            comp_obsolete: list[dict[str, Any]] = []
            rag_res, _ = await asyncio.to_thread(
                run_rag_fn,
                msg,
                None,
                citations,
                tool_events,
                flags,
                customer_context=customer_context,
                obsolete_citations_out=comp_obsolete,
            )
            if not rag_res.abstain:
                answer_text += "\n\n" + _render_rag_sections(rag_res, max_chunks=3)
            else:
                answer_text += f"\n\n**Policy Inquiry:** {format_abstained_answer(rag_res)}"
        return answer_text, citations, tool_events, False, flags
    return None


async def _handle_account_intent(
    *,
    msg: str,
    msg_lower: str,
    cif_number: str,
    history: list[dict[str, str]],
    correlation_id: str,
    run_mcp_fn: Callable[..., Awaitable[tuple[MCPToolResult, str]]],
    citations: list[dict[str, Any]],
    tool_events: list[dict[str, Any]],
    flags: list[str],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], bool, list[str]] | None:
    """Route transaction status, customer cards, recent transactions, and balance queries."""
    txn_match = _TXN_ID_RE.search(msg)
    if txn_match:
        txn_id = txn_match.group(1).upper()
        res, _ = await run_mcp_fn(
            "check_transaction_status",
            {"transaction_id": txn_id},
            cif_number,
            correlation_id,
            tool_events,
        )
        if not res.ok or res.data is None:
            return format_account_error(res, f"transaction `{txn_id}`"), citations, tool_events, False, flags
        d = res.data
        return (
            f"**Transaction Status — `{d['transaction_id']}`**\n"
            f"- Account: `{d['account_id']}` ({d['masked_account_number']})\n"
            f"- Merchant: {d['merchant']} ({d.get('category', 'GENERAL')})\n"
            f"- Amount: {d['amount']} {d['currency']} ({d['tx_type']})\n"
            f"- Status: **{d['status']}**\n"
            f"- Timestamp (UTC): `{d['created_at']}`",
            citations,
            tool_events,
            False,
            flags,
        )

    is_cards_intent = (
        any(
            kw in msg_lower
            for kw in (
                "my cards", "my credit card", "my debit card", "what cards do i have",
                "show my cards", "list my cards", "my credit limit",
            )
        )
        and not any(
            pol in msg_lower
            for pol in ("annual fee", "benefits", "perks", "lounge", "apr", "compare", "tier rules", "apply to me", "policy")
        )
    )
    if is_cards_intent:
        card_type = None
        if "debit" in msg_lower and "credit" not in msg_lower:
            card_type = "DEBIT"
        elif "credit" in msg_lower and "debit" not in msg_lower:
            card_type = "CREDIT"
        args: dict[str, Any] = {"card_type": card_type} if card_type else {}
        res, _ = await run_mcp_fn("get_customer_cards", args, cif_number, correlation_id, tool_events)
        if not res.ok or res.data is None:
            return format_account_error(res, "cards"), citations, tool_events, False, flags
        cards = res.data.get("cards") or []
        if not cards:
            return "No cards were found on your authenticated profile.", citations, tool_events, False, flags
        lines = ["**Your Cards (Read-Only Core Ledger)**"]
        for c in cards:
            lim = f" | Credit Limit: USD {c['credit_limit']}" if c.get("credit_limit") else ""
            lines.append(
                f"- `{c['card_id']}` ({c['card_tier']} {c['card_type']}, {c['masked_card_number']}){lim} — Status: {c['status']}"
            )
        return "\n".join(lines), citations, tool_events, False, flags

    explicit_acct = _ACCOUNT_ID_RE.search(msg)
    is_policy_limit_q = any(
        pol in msg_lower for pol in ("policy", "atm limit", "withdrawal limit", "pos limit", "daily limit", "deposit limit")
    )
    is_txn_intent = (
        any(
            kw in msg_lower
            for kw in (
                "recent transaction", "transactions", "recent activity", "last transactions",
                "statement", "spending history", "my debits", "my credits",
            )
        )
        and not is_policy_limit_q
    )
    if is_txn_intent:
        target_acct = resolve_followup_account_id(msg, history)
        txn_args: dict[str, Any] = {}
        if target_acct:
            txn_args["account_id"] = target_acct
        lim_match = _TXN_LIMIT_RE.search(msg)
        if lim_match:
            txn_args["limit"] = int(lim_match.group(1))
        if "pending" in msg_lower:
            txn_args["status"] = "PENDING"
        elif "failed" in msg_lower:
            txn_args["status"] = "FAILED"
        if "debit" in msg_lower and "credit" not in msg_lower:
            txn_args["tx_type"] = "DEBIT"
        elif "credit" in msg_lower and "debit" not in msg_lower:
            txn_args["tx_type"] = "CREDIT"
        res, _ = await run_mcp_fn("get_recent_transactions", txn_args, cif_number, correlation_id, tool_events)
        if not res.ok or res.data is None:
            return format_account_error(res, "transactions"), citations, tool_events, False, flags

        txns = res.data.get("transactions") or []
        if not txns:
            return "No transactions were found matching that filter on your profile.", citations, tool_events, False, flags
        scope_label = f" for `{target_acct}`" if target_acct else ""
        lines = [f"**Recent Transactions{scope_label}** (showing {len(txns)} of {res.data.get('total_matching', len(txns))})"]
        for t in txns:
            lines.append(
                f"- `{t['transaction_id']}` | `{t['account_id']}` ({t['masked_account_number']}) | "
                f"{t['merchant']} | {t['amount']} {t['currency']} ({t['tx_type']}) | "
                f"**{t['status']}** | `{t['created_at']}`"
            )
        return "\n".join(lines), citations, tool_events, False, flags

    is_balance_intent = (
        any(
            kw in msg_lower
            for kw in (
                "my balance", "account balance", "checking balance", "savings balance",
                "show my accounts", "my accounts", "how much money do i have",
                "balance of acc-", "balance for acc-", "check balance",
            )
        )
        or (explicit_acct is not None and not any(pol in msg_lower for pol in ("policy", "apy", "apr", "loan")))
    )
    if is_balance_intent:
        target_acct = resolve_followup_account_id(msg, history)
        bal_args = {"account_id": target_acct} if target_acct else {}
        res, _ = await run_mcp_fn("get_account_balance", bal_args, cif_number, correlation_id, tool_events)
        if not res.ok or res.data is None:
            return format_account_error(res, "account"), citations, tool_events, False, flags

        accts = res.data.get("accounts") or []
        if not accts:
            return "No accounts were found under your authenticated profile.", citations, tool_events, False, flags
        lines = ["**Your Account Balances (Read-Only Core Ledger)**"]
        for a in accts:
            lines.append(
                f"- `{a['account_id']}` ({a['account_type']}, {a['masked_account_number']}): "
                f"**{a['currency']} {a['balance']}** *(Status: {a['status']})*"
            )
        lines.append(f"\n_As of `{res.data.get('as_of', '')}` | Source: {res.data.get('source', 'Core Ledger')}_")
        return "\n".join(lines), citations, tool_events, False, flags

    return None


async def run_deterministic_fallback(
    *,
    cif_number: str,
    user_message: str,
    history: list[dict[str, str]],
    correlation_id: str,
    customer_context: dict[str, Any] | None,
    run_rag_fn: Callable[..., tuple[RetrievalResult, str]],
    run_mcp_fn: Callable[..., Awaitable[tuple[MCPToolResult, str]]],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], bool, list[str]]:
    """Deterministic multi-tool fallback executing real RAG + FastMCP 4 tools cleanly."""
    citations: list[dict[str, Any]] = []
    tool_events: list[dict[str, Any]] = []
    flags: list[str] = []
    msg = user_message.strip()
    msg_lower = msg.lower()

    # 0. Composite Multi-Tool Workflow: prefer explicit `to|into <CCY>` over `in <CCY>` so "in USD to EUR" targets EUR
    comp_conv = _CONVERT_BALANCE_TO_RE.search(msg) or _CONVERT_BALANCE_IN_RE.search(msg)
    if comp_conv and comp_conv.group(1).upper() not in _NON_CURRENCY_3:
        return await _handle_composite_balance_conversion(
            msg=msg,
            msg_lower=msg_lower,
            target_ccy=comp_conv.group(1).upper(),
            cif_number=cif_number,
            history=history,
            correlation_id=correlation_id,
            customer_context=customer_context,
            run_rag_fn=run_rag_fn,
            run_mcp_fn=run_mcp_fn,
            citations=citations,
            tool_events=tool_events,
            flags=flags,
        )

    # 1-3. FX MCP workflows
    fx_reply = await _handle_fx_intent(
        msg=msg,
        msg_lower=msg_lower,
        cif_number=cif_number,
        correlation_id=correlation_id,
        run_mcp_fn=run_mcp_fn,
        citations=citations,
        tool_events=tool_events,
        flags=flags,
        customer_context=customer_context,
        run_rag_fn=run_rag_fn,
    )
    if fx_reply is not None:
        return fx_reply

    # 4-7. Account MCP workflows
    acct_reply = await _handle_account_intent(
        msg=msg,
        msg_lower=msg_lower,
        cif_number=cif_number,
        history=history,
        correlation_id=correlation_id,
        run_mcp_fn=run_mcp_fn,
        citations=citations,
        tool_events=tool_events,
        flags=flags,
    )
    if acct_reply is not None:
        return acct_reply

    # 8. Public Policy & Product RAG (offloaded off asyncio event loop)
    rag_res, _ = await asyncio.to_thread(
        run_rag_fn,
        msg,
        None,
        citations,
        tool_events,
        flags,
        customer_context=customer_context,
    )
    if rag_res.abstain:
        return format_abstained_answer(rag_res), citations, tool_events, True, flags

    rendered = _render_rag_sections(rag_res)
    is_personal_q = any(
        kw in msg_lower
        for kw in ("my ", "for me", "apply to me", "do i ", "am i ", "my tier", "my card", "my segment")
    )
    if is_personal_q and customer_context:
        seg = customer_context.get("segment", "Retail")
        tiers = ", ".join(customer_context.get("card_tiers") or []) or "None"
        tier_banner = (
            f"**Personalized Policy Context (Server-Verified):** Customer Segment: **{seg}** | "
            f"Active Card Tiers: **{tiers}** *(public tier rules shown below are distinct from personal ledger balances)*.\n\n"
        )
        rendered = tier_banner + rendered

    return rendered, citations, tool_events, False, flags
