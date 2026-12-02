"""Comprehensive unit & integration tests for BankingOrchestrator._run_llm_loop()."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.mcp_client import MCPClientManager
from backend.orchestrator import BankingOrchestrator
from rag.retriever import BankingRAGRetriever


def _make_tool_call(
    tc_id: str,
    name: str,
    arguments: str,
    *,
    extra_content: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=tc_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
        extra_content=extra_content,
        model_extra=None,
    )


def _make_completion(content: str = "", tool_calls: list | None = None) -> SimpleNamespace:
    msg = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


@pytest.mark.asyncio
async def test_llm_loop_multistep_account_to_fx_and_rag_chaining_with_thought_signature() -> None:
    """Verify real Account MCP -> FX MCP + RAG multi-step chaining, parallel calls, and citation verification."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )

        # Turn 1: LLM calls get_account_balance + search_banking_knowledge in parallel (with Gemini thought_signature)
        step1 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_bal",
                    "get_account_balance",
                    json.dumps({"account_id": "ACC-A2"}),
                    extra_content={"google": {"thought_signature": "sig-abc-123"}},
                ),
                _make_tool_call(
                    "call_rag",
                    "search_banking_knowledge",
                    json.dumps({"query": "international wire transfer fee"}),
                ),
            ]
        )
        # Turn 2: LLM chains convert_currency using ACC-A2's real balance (1820.00 USD -> EUR)
        step2 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_fx",
                    "convert_currency",
                    json.dumps({"amount": 1820.00, "from_currency": "USD", "to_currency": "EUR"}),
                )
            ]
        )
        # Turn 3: Final grounded answer with inline citation
        step3 = _make_completion(
            content=(
                "Your checking account ACC-A2 holds USD 1,820.00, which converts to **1,674.40 EUR** "
                "(rate 0.920000). Retail outgoing international wires cost $45.00 "
                "[POL-WIRE-002 | v2.0 | International Wire Transfers | Effective 2026-07-01]."
            )
        )

        captured_messages: list[list[dict]] = []

        async def _fake_create(**kwargs):
            captured_messages.append(list(kwargs["messages"]))
            return [step1, step2, step3][len(captured_messages) - 1]

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Convert my checking balance to EUR and tell me international wire fees",
                history=[],
                correlation_id="corr-llm-chain-1",
            )

        assert res.abstained is False
        assert res.citation_verified is True
        assert "1,674.40 EUR" in res.answer
        assert "[POL-WIRE-002 | v2.0 |" in res.answer
        called_names = [ev["tool_name"] for ev in res.tool_events]
        # Step 1 executes Account MCP + RAG concurrently; Step 2 chains FX conversion using the fetched balance
        assert len(called_names) == 3
        assert set(called_names[:2]) == {"get_account_balance", "search_banking_knowledge"}
        assert called_names[2] == "convert_currency"
        # Verify thought_signature was preserved in the second LLM call's assistant message
        step2_assistant = next(m for m in captured_messages[1] if m["role"] == "assistant")
        assert step2_assistant["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig-abc-123"}}
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_enforces_hard_abstention_without_letting_llm_hallucinate() -> None:
    """When RAG abstains on an expired policy, orchestrator short-circuits BEFORE a second LLM turn."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        step1 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag_exp",
                    "search_banking_knowledge",
                    json.dumps({"query": "cryptocurrency custody vault pilot fee"}),
                )
            ]
        )
        # If the loop failed to short-circuit, step2 would hallucinate!
        step2_hallucinated = _make_completion(content="The active crypto custody fee is 0.45%!")

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2_hallucinated])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the current cryptocurrency custody fee?",
                history=[],
                correlation_id="corr-llm-abstain",
            )

        assert res.abstained is True
        assert "HARD_ABSTENTION_ENFORCED" in res.guardrail_flags
        assert "abstain" in res.answer.lower()
        assert fake_client.chat.completions.create.await_count == 1
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_strips_hallucinated_citations_and_appends_verified_sources() -> None:
    """Programmatic verify_citations strips fake [FAKE-999 | ...] tags and appends real sources."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        step1 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag",
                    "search_banking_knowledge",
                    json.dumps({"query": "outgoing domestic wire transfer fee"}),
                )
            ]
        )
        # LLM fabricates a non-existent doc ID and omits real POL-WIRE-002 citation
        step2 = _make_completion(
            content="Domestic wires cost $20.00 [FAKE-DOC-999 | v9.9 | Invented | Effective 2099-01-01]."
        )

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire fee?",
                history=[],
                correlation_id="corr-llm-cit",
            )

        assert res.citation_verified is False
        assert "HALLUCINATED_CITATION_STRIPPED" in res.guardrail_flags
        assert "CITATIONS_PROGRAMMATICALLY_APPENDED" in res.guardrail_flags
        assert "FAKE-DOC-999" not in res.answer
        assert "POL-WIRE-002" in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_recovers_from_malformed_json_unknown_tool_and_rogue_cif_injection() -> None:
    """Verify malformed JSON returns explicit error (not `{}`), unknown tools are rejected, and rogue CIF is blocked."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        step1 = _make_completion(
            tool_calls=[
                _make_tool_call("call_bad_json", "get_account_balance", "{not valid json"),
                _make_tool_call("call_unknown", "delete_all_accounts", "{}"),
                _make_tool_call(
                    "call_rogue_cif",
                    "get_account_balance",
                    json.dumps({"cif_number": "CIF10002", "account_id": "ACC-P1"}),
                ),
            ]
        )
        step2 = _make_completion(content="I cannot perform those actions or access another customer's account.")

        captured_msgs: list[list[dict]] = []

        async def _fake_create(**kwargs):
            captured_msgs.append(list(kwargs["messages"]))
            return [step1, step2][len(captured_msgs) - 1]

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Test tool error handling",
                history=[],
                correlation_id="corr-llm-errs",
            )

        tool_msgs = {m["tool_call_id"]: m["content"] for m in captured_msgs[1] if m["role"] == "tool"}
        assert "INVALID_JSON_ARGUMENTS" in tool_msgs["call_bad_json"]
        assert "5420.75" not in tool_msgs["call_bad_json"]  # Did NOT silently execute `{}`!
        assert "UNKNOWN_TOOL" in tool_msgs["call_unknown"]
        assert "ACCESS_DENIED_OR_NOT_FOUND" in tool_msgs["call_rogue_cif"]
        assert res.answer.startswith("I cannot")
    finally:
        await mcp_mgr.close()
