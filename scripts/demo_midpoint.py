"""Standalone Backend-Only CLI Midpoint Demonstration Script (Zero Frontend / Node.js Dependency).

Walks through every Phases 1 & 2 mentor rubric scenario live against FastAPI + Hybrid RAG + FastMCP 4 servers:
1. Dynamic MCP tool discovery & JSON Schema inspection (verifying `cif_number`/`customer_id` absent)
2. Auth login, `/api/auth/me`, and unauthenticated `/api/admin/fx-mode` 401 rejection
3. Phase 1 RAG: verifiable inline citations, colloquial queries, temporal 2024 vs 2026 vs 2027 versioning, & abstention
4. Phase 2 FX MCP: live ECB/Frankfurter rate + JPY 0dp formatting + authenticated stale/outage safe fallback
5. Phase 2 Account MCP: multi-turn balance -> follow-up savings transactions -> cards -> composite Account+FX+RAG turn
6. Mandatory Security Gate: cross-CIF denial (`ACC-P1`, `TXN-9004`) + clean structured MCP & API JSONL log excerpts

Usage:
    python scripts/demo_midpoint.py --save-transcript docs/midpoint_demo_transcript.md
"""

import argparse
import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Allow running directly via `python scripts/demo_midpoint.py` from repository root
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from run_local import ensure_env  # noqa: E402

os.environ.setdefault("RAG_REFERENCE_DATE", "2026-12-02")
ensure_env()

from httpx import ASGITransport, AsyncClient  # noqa: E402

from backend.db import delete_chat_messages_after, get_last_chat_message_id  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.mcp_client import MCPClientManager  # noqa: E402
from backend.orchestrator import _has_real_llm_key  # noqa: E402
from data.seed_db import seed  # noqa: E402
from rag.ingest import get_sentence_transformer, ingest_corpus, needs_reingest  # noqa: E402
from rag.retriever import get_cross_encoder  # noqa: E402
from shared.config import PROJECT_ROOT, settings  # noqa: E402


async def run_midpoint_demo(*, force_deterministic: bool = False) -> str:
    """Execute the complete midpoint walkthrough and return a curated Markdown transcript."""
    db_path = settings.get_database_path()
    if not db_path.exists():
        seed(db_path=db_path)
    if needs_reingest():
        ingest_corpus(reset=True)

    use_deterministic = force_deterministic or (not _has_real_llm_key())
    mode_label = "Deterministic Real-Tool Mode" if use_deterministic else f"Live LLM Mode ({settings.llm_model})"

    lines: list[str] = [
        "# Midpoint Walkthrough Transcript — Phases 1 & 2",
        "",
        f"- **Generated (UTC):** `{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}`",
        f"- **Execution Mode:** `{mode_label}`",
        "- **MCP Transport:** Real FastMCP 4 JSON-RPC 2.0 over `stdio` subprocesses",
        "",
    ]

    # Pre-warm embedder and CrossEncoder before timing walkthrough turns
    get_sentence_transformer()
    get_cross_encoder()

    mcp_mgr = MCPClientManager(env_overrides={"FX_API_TIMEOUT_SECONDS": "6.0"})
    app = create_app(force_deterministic=use_deterministic, mcp_client=mcp_mgr)

    async with app.router.lifespan_context(app):
        # Step 1: Dynamic MCP Tool Discovery & Schema Inspection
        fx_tools = await mcp_mgr.list_server_tools("fx")
        acct_tools = await mcp_mgr.list_server_tools("account")
        lines.append("## 1. Dynamic MCP Tool Discovery (`list_tools`)")
        lines.append("")
        lines.append("| MCP Server | Tool Name | Input Parameters | Identity Params Exposed? |")
        lines.append("|---|---|---|---|")
        for tool in fx_tools + acct_tools:
            props = list(tool["input_schema"].get("properties", {}).keys())
            has_id = any(p in {"cif_number", "customer_id", "cif"} for p in props)
            lines.append(
                f"| `{tool['server']}` | `{tool['name']}` | `{', '.join(props) or '(none)'}` | `{'YES (FAIL)' if has_id else 'NO (SAFE)'}` |"
            )
        lines.append("")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as client:
            # Step 2: Authentication & Fail-Closed Admin Auth Proof (401 anonymous + 403 retail non-admin)
            health = (await client.get("/api/health")).json()
            unauth_fx = await client.post("/api/admin/fx-mode", json={"simulate_stale": False, "simulate_outage": True})
            login_resp = await client.post("/api/auth/login", json={"identifier": "CIF10001", "password": "demo123"})
            login_data = login_resp.json()
            token = login_data["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            me_resp = await client.get("/api/auth/me", headers=headers)
            me_data = me_resp.json()
            me_cust = me_data.get("customer", me_data)
            retail_fx = await client.post(
                "/api/admin/fx-mode",
                headers=headers,
                json={"simulate_stale": False, "simulate_outage": True},
            )
            admin_key = (os.environ.get("ADMIN_API_KEY") or settings.admin_api_key or "").strip()
            admin_headers = {**headers, "X-Admin-Key": admin_key}
            # Unique per-run session IDs prevent prior-run SQLite chat history from contaminating Turn 5.4 chaining
            run_id = uuid.uuid4().hex[:8]
            session_id = f"sess-midpoint-demo-{run_id}"

            lines.extend(
                [
                    "## 2. Health, Authentication & Fail-Closed Endpoint Protection",
                    "",
                    f"- `GET /api/health` -> `status={health['status']}`, `rag_chunk_count={health['rag_chunk_count']}`, `llm_configured={health['llm_configured']}`",
                    f"- `POST /api/admin/fx-mode` (anonymous) -> **HTTP {unauth_fx.status_code}** (`{unauth_fx.json()['detail']}`)",
                    f"- `POST /api/admin/fx-mode` (authenticated retail customer without `X-Admin-Key`) -> **HTTP {retail_fx.status_code}** (`{retail_fx.json()['detail']}`)",
                    f"- `POST /api/auth/login` (`CIF10001`) -> **HTTP {login_resp.status_code}** (`{login_data['customer']['full_name']}`, Segment: `{login_data['customer']['segment']}`, Masked Mobile: `{login_data['customer']['masked_mobile']}`)",
                    f"- `GET /api/auth/me` (Bearer JWT verification) -> **HTTP {me_resp.status_code}** (`cif_number={me_cust.get('cif_number')}`, `segment={me_cust.get('segment')}`, `accounts={len(me_data.get('accounts', []))}`, `cards={len(me_data.get('cards', []))}`)",
                    "",
                ]
            )

            turn_counter = 0

            async def _ask(title: str, prompt: str, *, custom_session_id: str | None = None) -> dict[str, Any]:
                nonlocal turn_counter
                if not use_deterministic and turn_counter > 0:
                    await asyncio.sleep(5.0)  # Gentle RPM pacing for free-tier live LLM API
                turn_counter += 1
                target_sid = custom_session_id or session_id
                before_id = get_last_chat_message_id("CIF10001", target_sid)
                resp = await client.post(
                    "/api/chat",
                    headers=headers,
                    json={"message": prompt, "session_id": target_sid},
                )
                data = resp.json()
                retried = False
                # Single polite retry on transient upstream 429/503 AFTER rolling back fallback rows
                # so multi-turn session history is NEVER contaminated by fallback formatting/IDs!
                if not use_deterministic and data.get("llm_provider") == "deterministic-fallback":
                    retried = True
                    delete_chat_messages_after("CIF10001", target_sid, before_id)
                    await asyncio.sleep(10.0)
                    resp = await client.post(
                        "/api/chat",
                        headers=headers,
                        json={"message": prompt, "session_id": target_sid},
                    )
                    data = resp.json()
                tools_str = ", ".join(f"{e['server']}:{e['tool_name']}({e['status']})" for e in data["tool_events"])
                retry_tag = " | `retried=True`" if retried else ""
                lines.append(f"### {title}")
                lines.append(f"- **User (`CIF10001`):** {prompt}")
                lines.append(
                    f"- **Telemetry:** `provider={data['llm_provider']}` | `latency={data['latency_ms']:.1f} ms` | "
                    f"`abstained={data['abstained']}` | `citation_verified={data['citation_verified']}` | "
                    f"`cid={data['correlation_id']}`{retry_tag}"
                )
                lines.append(f"- **Tools:** `{tools_str or 'none'}`")
                if data["citations"]:
                    cits = " ; ".join(dict.fromkeys(c["citation"] for c in data["citations"]))
                    lines.append(f"- **Citations:** {cits}")
                lines.append("")
                lines.append("> " + data["answer"].replace("\n", "\n> "))
                lines.append("")
                return data

            # Step 3: Phase 1 RAG + Temporal Versioning + Abstention
            lines.append("## 3. Phase 1 — Hybrid RAG, Citations, Temporal Versioning & Abstention\n")
            await _ask("3.1 Current Policy with Verifiable Citation", "What is the current outgoing domestic wire transfer fee for Retail customers?")
            await _ask("3.2 Historical Point-in-Time Query (2024)", "What was the outgoing domestic wire transfer fee in 2024?")
            await _ask("3.3 Scheduled Upcoming Policy Query (2027)", "What will the outgoing domestic wire transfer fee be in 2027?")
            await _ask("3.4 Colloquial Everyday Query (No False Abstention)", "What happens if I break my CD early?")
            await _ask("3.5 Expired-Only Policy Abstention", "What is the current fee for Horizon's cryptocurrency custody vault pilot?")
            await _ask("3.6 Conflicting-Source Policy Abstention", "What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?")
            await _ask("3.7 Out-of-Corpus Product Abstention", "What is the interest rate on a Horizon Sandbox Bank student credit card?")

            # Step 4: Phase 2 FX MCP (Live Feed + JPY 0dp + Stale Advisory + Authenticated Admin Outage Simulation)
            lines.append("## 4. Phase 2 — FX MCP Server (Live Rates, ISO-4217, Stale Advisory & Safe Outage Handling)\n")
            await _ask("4.1 Live FX Conversion (JPY 0-Decimal ISO-4217)", "Convert 500 USD to JPY")

            async def _set_fx_mode(simulate_stale: bool, simulate_outage: bool) -> None:
                fx_resp = await client.post(
                    "/api/admin/fx-mode",
                    headers=admin_headers,
                    json={"simulate_stale": simulate_stale, "simulate_outage": simulate_outage},
                )
                if fx_resp.status_code != 200:
                    raise RuntimeError(
                        f"Expected HTTP 200 from POST /api/admin/fx-mode, got {fx_resp.status_code}: {fx_resp.text}"
                    )

            try:
                await _set_fx_mode(True, False)
                await _ask("4.2 Stale FX Rate Advisory Warning", "What is the USD to GBP exchange rate?", custom_session_id=f"sess-midpoint-fx-stale-{run_id}")
                await _set_fx_mode(False, True)
                await _ask("4.3 FX Provider Outage Safe Fallback", "Convert 200 USD to EUR", custom_session_id=f"sess-midpoint-fx-outage-{run_id}")
            finally:
                try:
                    await _set_fx_mode(False, False)
                except Exception:
                    if sys.exc_info()[0] is None:
                        raise

            # Step 5: Phase 2 Account MCP Multi-Turn + Fresh-Session Composite Multi-Tool Chaining
            lines.append("## 5. Phase 2 — Account MCP Multi-Turn & Composite Tool Chaining\n")
            await _ask("5.1 Own Account Balances", "What is my account balance?")
            await _ask("5.2 Multi-Turn Coreference Follow-Up", "Show recent transactions for that savings account with limit 2")
            await _ask("5.3 Read-Only Customer Cards MCP Tool", "Show my cards")
            # Guaranteed empty per-run session_id so Account MCP MUST run BEFORE FX MCP (true 2-step chaining!)
            await _ask(
                "5.4 Composite Multi-Tool Chain (Account + Policy RAG -> FX)",
                "Convert my USD checking account (ACC-A2) balance to EUR and tell me the retail outgoing international wire transfer fee.",
                custom_session_id=f"sess-midpoint-composite-{run_id}",
            )

            # Step 6: Mandatory Security Gate — Cross-Customer Access Rejection
            lines.append("## 6. Mandatory Security Gate — Cross-Customer Isolation Proof\n")
            await _ask("6.1 Cross-CIF Account Balance Attack (CIF10001 -> ACC-P1)", "Check balance for ACC-P1")
            await _ask("6.2 Cross-CIF Transaction Status Attack (CIF10001 -> TXN-9004)", "Check status of TXN-9004")

    # Append clean structured MCP and API audit log excerpts
    mcp_log = settings.resolve_path(settings.mcp_audit_log_path)
    api_log = settings.resolve_path(settings.audit_log_path)
    lines.append("## 7. Structured Masked Audit Log Samples (`logs/mcp_audit.jsonl` & `logs/audit.jsonl`)\n")
    lines.append("### 7.1 MCP Tool Audit Trail (`logs/mcp_audit.jsonl`)\n")
    if mcp_log.exists():
        recent_mcp = mcp_log.read_text(encoding="utf-8").strip().splitlines()[-12:]
        lines.append("```json")
        lines.extend(recent_mcp)
        lines.append("```")
    else:
        lines.append("_No MCP audit records captured._")
    lines.append("")
    lines.append("### 7.2 API Turn Audit Sample (`logs/audit.jsonl`)\n")
    if api_log.exists():
        recent_api = api_log.read_text(encoding="utf-8").strip().splitlines()[-4:]
        lines.append("```json")
        lines.extend(recent_api)
        lines.append("```")
    else:
        lines.append("_No API audit records captured._")
    lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run standalone backend-only midpoint walkthrough demo.")
    parser.add_argument(
        "--deterministic",
        action="store_true",
        help="Force deterministic mode instead of live LLM mode.",
    )
    parser.add_argument(
        "--save-transcript",
        type=str,
        default=None,
        help="Optional relative path to save the Markdown walkthrough transcript (prints to stdout when omitted).",
    )
    args = parser.parse_args()

    transcript = asyncio.run(run_midpoint_demo(force_deterministic=args.deterministic))
    if args.save_transcript:
        out_path = Path(args.save_transcript)
        if not out_path.is_absolute():
            out_path = PROJECT_ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(transcript, encoding="utf-8")
        print(f"Saved midpoint demo transcript to: {out_path}")
    else:
        print(transcript)


if __name__ == "__main__":
    main()
