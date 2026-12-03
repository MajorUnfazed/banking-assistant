"""Comprehensive unit & integration tests for BankingOrchestrator._run_llm_loop()."""

import json
from types import SimpleNamespace
from typing import Any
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
                "(rate 0.920000). Retail outgoing international wires cost $40.00 "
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
        assert res.abstained is True
        assert "HALLUCINATED_CITATION_STRIPPED" in res.guardrail_flags
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res.guardrail_flags
        assert "FAKE-DOC-999" not in res.answer
        assert "**Verified Sources:**" not in res.answer

        # Clean grounded answer that merely omitted brackets DOES receive programmatic citation repair
        step2_clean = _make_completion(content="Domestic wires cost $20.00 for Retail customers.")
        fake_client_clean = MagicMock()
        fake_client_clean.chat.completions.create = AsyncMock(side_effect=[step1, step2_clean])
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client_clean),
        ):
            res_clean = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire fee?",
                history=[],
                correlation_id="corr-llm-cit-clean",
            )
        assert res_clean.citation_verified is True
        assert "CITATIONS_PROGRAMMATICALLY_APPENDED" in res_clean.guardrail_flags
        assert "POL-WIRE-002" in res_clean.answer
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


@pytest.mark.asyncio
async def test_llm_loop_rejects_spoofed_citation_metadata_and_unverified_numeric_claims() -> None:
    """Reject spoofed version/date on a real doc ID AND flag ungrounded dollar hallucinations."""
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
        # Real doc ID POL-WIRE-002, but spoofed v9.9 / 2099-01-01 AND hallucinated $999.00 fee!
        step2 = _make_completion(
            content="Domestic wires cost $999.00 [POL-WIRE-002 | v9.9 | Invented | Effective 2099-01-01]."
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
                correlation_id="corr-llm-spoof",
            )

        assert res.citation_verified is False
        assert res.abstained is True
        assert "CITATION_METADATA_MISMATCH" in res.guardrail_flags
        assert "HALLUCINATED_CITATION_STRIPPED" in res.guardrail_flags
        assert "UNVERIFIED_NUMERIC_CLAIM" in res.guardrail_flags
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res.guardrail_flags
        assert "v9.9" not in res.answer
        assert "$999.00" not in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_forces_rag_verification_when_llm_skips_rag_on_policy_query() -> None:
    """When tool_choice=auto skips RAG on a policy query with a fake citation, orchestrator forces RAG check."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        # LLM answers directly without calling search_banking_knowledge and fabricates a fake citation!
        step1 = _make_completion(
            content="The domestic wire fee is $999.00 [POL-FAKE-999 | v1.0 | Fake | Effective 2026-01-01]."
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire transfer fee?",
                history=[],
                correlation_id="corr-llm-skip-rag",
            )

        assert "RAG_VERIFICATION_FORCED" in res.guardrail_flags
        assert "HALLUCINATED_CITATION_STRIPPED" in res.guardrail_flags
        assert "UNVERIFIED_NUMERIC_CLAIM" in res.guardrail_flags
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res.guardrail_flags
        assert "POL-FAKE-999" not in res.answer
        assert "$999.00" not in res.answer
        assert res.citation_verified is False
        assert res.abstained is True
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_propagates_voluntary_abstention_without_appending_verified_sources() -> None:
    """When LLM voluntarily abstains on an unoffered product, abstained=True and no Verified Sources appended."""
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
                    json.dumps({"query": "auto insurance"}),
                )
            ]
        )
        step2 = _make_completion(
            content=(
                "Horizon Sandbox Bank does not offer auto insurance policies. "
                "Our Auto Loan product only requires borrowers to maintain third-party auto insurance."
            )
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Does Horizon Sandbox Bank offer auto insurance?",
                history=[],
                correlation_id="corr-llm-vol-abstain",
            )

        assert res.abstained is True
        assert "**Verified Sources:**" not in res.answer
        assert res.citations == []
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_max_steps_synthesized_preserves_accumulated_tool_work() -> None:
    """When LLM emits tool calls for all 6 steps without terminating, MAX_STEPS_SYNTHESIZED preserves tool output."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        looping_step = _make_completion(
            tool_calls=[
                _make_tool_call("call_bal", "get_account_balance", json.dumps({"account_id": "ACC-A1"}))
            ]
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[looping_step] * 6)

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Check my savings balance",
                history=[],
                correlation_id="corr-llm-maxsteps",
            )

        assert "MAX_STEPS_SYNTHESIZED" in res.guardrail_flags
        assert res.llm_provider.endswith("+synthesized")
        assert "ACC-A1" in res.answer
        assert "{" not in res.answer and "}" not in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_fx_outage_with_fallback_rag_abstention_reports_fx_outage() -> None:
    """When FX MCP fails with FX_SERVICE_UNAVAILABLE and LLM tries RAG fallback which abstains, report FX outage."""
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
                    "call_fx",
                    "convert_currency",
                    json.dumps({"amount": 200, "from_currency": "USD", "to_currency": "EUR"}),
                )
            ]
        )
        step2 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag",
                    "search_banking_knowledge",
                    json.dumps({"query": "live spot FX rate USD to EUR"}),
                )
            ]
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2])

        from backend.mcp_client import MCPToolResult

        outage_result = MCPToolResult(
            ok=False,
            tool_name="convert_currency",
            server="fx",
            data=None,
            error_code="FX_SERVICE_UNAVAILABLE",
            error_message="Simulated FX provider outage",
            latency_ms=12.0,
        )

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
            patch.object(mcp_mgr, "call_fx_tool", new=AsyncMock(return_value=outage_result)),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Convert 200 USD to EUR",
                history=[],
                correlation_id="corr-llm-fx-outage",
            )

        assert res.abstained is True
        assert "FX_OUTAGE_ABSTENTION_ENFORCED" in res.guardrail_flags
        assert "FX" in res.answer or "exchange" in res.answer.lower()
        assert "unavailable" in res.answer.lower()
        assert "public policy" not in res.answer.lower()
        assert res.citations == []
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_skip_rag_grounded_revision_omits_empty_tools_and_succeeds() -> None:
    """When skip-RAG catches hallucinated numbers, 1-turn grounded revision omits tools/tool_choice and succeeds."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        step1 = _make_completion(
            content="The domestic wire fee is $999.00 [POL-FAKE-999 | v1.0 | Fake | Effective 2026-01-01]."
        )
        step2 = _make_completion(
            content=(
                "The outgoing domestic wire transfer fee for Retail customers is $20.00 per wire "
                "[POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
            )
        )
        seen_kwargs: list[dict[str, Any]] = []

        async def _fake_create(**kwargs: Any) -> Any:
            seen_kwargs.append(kwargs)
            return step1 if len(seen_kwargs) == 1 else step2

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire transfer fee?",
                history=[],
                correlation_id="corr-llm-grounded-rev",
            )

        assert len(seen_kwargs) == 2
        assert "tools" not in seen_kwargs[1]
        assert "tool_choice" not in seen_kwargs[1]
        assert "RAG_VERIFICATION_FORCED" in res.guardrail_flags
        assert "GROUNDED_REVISION_APPLIED" in res.guardrail_flags
        assert res.citation_verified is True
        assert "$20.00" in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_partial_discovery_recovers_dropped_server_tools() -> None:
    """After a TTL-expired partial discovery drops FX tools, _resolve_tool_server refreshes and recovers them."""
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=True,
        )
        # First full discovery populates cache
        await orch._get_openai_tool_defs()
        assert orch._tool_server_map.get("convert_currency") == "fx"

        # Simulate TTL expiry + FX server transient failure during refresh
        orch._tool_defs_cached_at = 0.0
        real_list = mcp_mgr.list_server_tools

        async def _flaky_list(server: str) -> list[dict[str, Any]]:
            if server == "fx":
                raise RuntimeError("FX temporarily restarting")
            return await real_list(server)  # type: ignore[arg-type]

        with patch.object(mcp_mgr, "list_server_tools", side_effect=_flaky_list):
            await orch._get_openai_tool_defs()
        assert "convert_currency" not in orch._tool_server_map
        assert orch._partial_discovery is True

        # Now FX is back: _resolve_tool_server MUST refresh and recover 'fx'
        resolved = await orch._resolve_tool_server("convert_currency")
        assert resolved == "fx"
        assert orch._partial_discovery is False
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_llm_loop_mcp_validation_error_on_limit_prompt_not_clobbered_by_forced_rag() -> None:
    """When Account MCP returns INVALID_PARAMS on 'limit 100', orchestrator MUST NOT trigger RAG_VERIFICATION_FORCED."""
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
                    "call_txns",
                    "get_recent_transactions",
                    json.dumps({"limit": 100}),
                )
            ]
        )
        step2 = _make_completion(
            content="The maximum limit for recent transactions is 50 per request. Please specify a limit between 1 and 50."
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Show my recent transactions with limit 100",
                history=[],
                correlation_id="corr-llm-mcp-err-noclbr",
            )

        assert "RAG_VERIFICATION_FORCED" not in res.guardrail_flags
        assert "HARD_ABSTENTION_ENFORCED" not in res.guardrail_flags
        assert res.abstained is False
        assert "50" in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_round6_post_rag_grounded_revision_and_partial_composite_and_worker_classification() -> None:
    """Verify post-RAG 1-turn revision, non-abstained partial composite turns, and MCP error/worker guards."""
    from backend.mcp_client import _classify_error_code, _PersistentServerWorker

    # 1. Domain code checked before 'VALIDATION ERROR' fallback + UNKNOWN_TOOL + Pydantic spoof protection
    assert _classify_error_code("INVALID_AMOUNT: validation error parsing decimal") == "INVALID_AMOUNT"
    assert _classify_error_code("Unknown tool: non_existent") == "UNKNOWN_TOOL"
    assert _classify_error_code('1 validation error for get_recent_transactions\nlimit\n  input_value="UNAUTHORIZED"') == "INVALID_PARAMS"

    # Stopped worker guard
    stopped_worker = _PersistentServerWorker(lambda: None, 1.0, "fx")  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="not running"):
        await stopped_worker.request("list_tools")

    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )

        # 2. Post-RAG 1-turn grounded revision fixes hallucinated citation/number after search_banking_knowledge ran
        step1_rag = _make_completion(
            tool_calls=[
                _make_tool_call("c_rag", "search_banking_knowledge", json.dumps({"query": "outgoing domestic wire fee"}))
            ]
        )
        step2_bad = _make_completion(
            content="The fee is $999.00 [POL-FAKE-999 | v9.0 | Invented | Effective 2099-01-01]."
        )
        step3_rev = _make_completion(
            content=(
                "The outgoing domestic wire transfer fee for Retail customers is $20.00 "
                "[POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
            )
        )
        seen_kwargs: list[dict[str, Any]] = []

        async def _fake_rev(**kwargs: Any) -> Any:
            seen_kwargs.append(kwargs)
            return [step1_rag, step2_bad, step3_rev][len(seen_kwargs) - 1]

        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=_fake_rev)
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            rev_res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire fee?",
                history=[],
                correlation_id="corr-r6-post-rag-rev",
            )
        assert len(seen_kwargs) == 3
        assert "tools" not in seen_kwargs[2]
        assert "GROUNDED_REVISION_APPLIED" in rev_res.guardrail_flags
        assert rev_res.citation_verified is True
        assert "$20.00" in rev_res.answer

        # 3. Partial composite turn: Account balance succeeds + FX fails -> abstained MUST be False
        from backend.mcp_client import MCPToolResult

        outage_result = MCPToolResult(
            ok=False,
            tool_name="convert_currency",
            server="fx",
            data=None,
            error_code="FX_SERVICE_UNAVAILABLE",
            error_message="Simulated outage",
            latency_ms=8.0,
        )
        p_step1 = _make_completion(
            tool_calls=[
                _make_tool_call("c_bal", "get_account_balance", json.dumps({"account_id": "ACC-A1"})),
                _make_tool_call("c_fx", "convert_currency", json.dumps({"amount": 5420.75, "from_currency": "USD", "to_currency": "EUR"})),
            ]
        )
        p_step2 = _make_completion(
            content=(
                "Your Everyday Savings balance (ACC-A1) is $5,420.75. However, the live FX rate provider "
                "is currently unavailable, so I cannot complete the EUR conversion right now."
            )
        )
        partial_client = MagicMock()
        partial_client.chat.completions.create = AsyncMock(side_effect=[p_step1, p_step2])
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=partial_client),
            patch.object(mcp_mgr, "call_fx_tool", new=AsyncMock(return_value=outage_result)),
        ):
            part_res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Check my ACC-A1 balance and convert it to EUR",
                history=[],
                correlation_id="corr-r6-partial",
            )
        assert part_res.abstained is False
        assert part_res.citation_verified is True
        assert "5,420.75" in part_res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_round7_orchestrator_strips_fallback_thought_tags_before_citation_verification() -> None:
    """Leaked <thought> tags containing fake amounts/citations are stripped BEFORE verify_citations()."""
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
                    json.dumps({"query": "outgoing domestic wire transfer fee for retail customers"}),
                )
            ]
        )
        step2 = _make_completion(
            content=(
                "<thought>Fake $999.00 [POL-FAKE-999]</thought>"
                "The outgoing domestic wire transfer fee for Retail customers is $20.00 "
                "[POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
            )
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the outgoing domestic wire transfer fee for Retail customers?",
                history=[],
                correlation_id="corr-r7-thought-strip",
            )

        assert "<thought>" not in res.answer
        assert "POL-FAKE-999" not in res.answer
        assert "MODEL_THOUGHTS_STRIPPED" in res.guardrail_flags
        assert "UNVERIFIED_NUMERIC_CLAIM" not in res.guardrail_flags
        assert res.citation_verified is True
        assert "$20.00" in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_local_rag_rejects_string_false_coercion() -> None:
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        real_ret = BankingRAGRetriever()
        seen_inc: list[bool] = []
        orig_retrieve = real_ret.retrieve

        def _spy_retrieve(*args: Any, **kwargs: Any) -> Any:
            seen_inc.append(bool(kwargs.get("include_inactive", False)))
            return orig_retrieve(*args, **kwargs)

        real_ret.retrieve = _spy_retrieve  # type: ignore[method-assign]
        orch = BankingOrchestrator(retriever=real_ret, mcp_client=mcp_mgr, force_deterministic=False)

        # 1. String "false" maps strictly to False (never bool("false") == True)
        step1_false = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag_false",
                    "search_banking_knowledge",
                    json.dumps({"query": "outgoing domestic wire transfer fee", "include_inactive": "false"}),
                )
            ]
        )
        step2_false = _make_completion(
            content=(
                "The domestic wire fee is $20.00 "
                "[POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
            )
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1_false, step2_false])
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res_false = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the wire fee?",
                history=[],
                correlation_id="corr-r8-bool-false",
            )
        assert seen_inc == [False]
        assert res_false.abstained is False

        # 2. Invalid string "maybe" returns INVALID_PARAMS error without invoking retriever
        seen_inc.clear()
        step1_maybe = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag_bad",
                    "search_banking_knowledge",
                    json.dumps({"query": "wire fee", "include_inactive": "maybe"}),
                )
            ]
        )
        step2_maybe = _make_completion(content="Please clarify boolean parameter.")
        fake_client_bad = MagicMock()
        fake_client_bad.chat.completions.create = AsyncMock(side_effect=[step1_maybe, step2_maybe])
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client_bad),
        ):
            res_maybe = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Check parameters",
                history=[],
                correlation_id="corr-r8-bool-maybe",
            )
        assert seen_inc == []
        assert any(
            ev["tool_name"] == "search_banking_knowledge"
            and ev["status"] == "error"
            and "INVALID_PARAMS" in ev["summary"]
            for ev in res_maybe.tool_events
        )
    finally:
        await mcp_mgr.close()


def test_run_rag_tool_does_not_swallow_internal_type_error() -> None:
    class _BuggyRetriever:
        def retrieve(
            self,
            query: str,
            top_k: int = 5,
            category: str | None = None,
            include_inactive: bool = False,
            customer_segment: str | None = None,
            card_tiers: list[str] | None = None,
            as_of_date: str | None = None,
        ) -> Any:
            raise TypeError("internal bug inside retriever")

    orch = BankingOrchestrator(
        retriever=_BuggyRetriever(),  # type: ignore[arg-type]
        mcp_client=MCPClientManager(),
        force_deterministic=True,
    )
    with pytest.raises(TypeError, match="internal bug"):
        orch._run_rag_tool(
            "wire fee",
            None,
            [],
            [],
            [],
            as_of_date="2026-07-01",
        )


@pytest.mark.asyncio
async def test_step0_ooc_with_category_filter_cannot_be_bypassed_by_llm_rewrite() -> None:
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
                    "call_rag_ooc",
                    "search_banking_knowledge",
                    json.dumps({"query": "student credit card interest rate", "category": "cards"}),
                )
            ]
        )
        # Should NEVER reach step 2 rewrite ("credit card")!
        step2_rewrite = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag_bypass",
                    "search_banking_knowledge",
                    json.dumps({"query": "credit card"}),
                )
            ]
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, step2_rewrite])

        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the interest rate on a Horizon Sandbox Bank student credit card?",
                history=[],
                correlation_id="corr-r8-turn37",
            )
        assert fake_client.chat.completions.create.await_count == 1
        assert res.abstained is True
        assert res.citations == []
        assert "HARD_ABSTENTION_ENFORCED" in res.guardrail_flags
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_fallback_does_not_convert_wrong_account_type() -> None:
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=True,
        )
        # CIF10004 (Meera Iyer) ONLY has ACC-S1 (SAVINGS), NO CURRENT/checking account
        res = await orch.handle_turn(
            cif_number="CIF10004",
            user_message="Convert my checking account balance to EUR",
            history=[],
            correlation_id="corr-r8-acct-type",
        )
        called = [ev["tool_name"] for ev in res.tool_events]
        assert "get_account_balance" in called
        assert "convert_currency" not in called
        assert "ACC-S1" in res.answer
        assert "SAVINGS" in res.answer
        assert "do not have a **CURRENT (checking)** account" in res.answer
    finally:
        await mcp_mgr.close()


@pytest.mark.asyncio
async def test_unverified_draft_fails_closed_after_failed_revision_or_exception() -> None:
    mcp_mgr = MCPClientManager()
    await mcp_mgr.start()
    try:
        orch = BankingOrchestrator(
            retriever=BankingRAGRetriever(),
            mcp_client=mcp_mgr,
            force_deterministic=False,
        )
        # Case A: RAG evidence says $20.00; draft hallucinates $500.00; revision still hallucinates $700.00 -> fail closed
        step1 = _make_completion(
            tool_calls=[
                _make_tool_call(
                    "call_rag",
                    "search_banking_knowledge",
                    json.dumps({"query": "outgoing domestic wire transfer fee"}),
                )
            ]
        )
        bad_draft = _make_completion(
            content="The domestic wire fee is $500.00 [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
        )
        still_bad_revision = _make_completion(
            content="Revised fee is $700.00 [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = AsyncMock(side_effect=[step1, bad_draft, still_bad_revision])
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client),
        ):
            res_a = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire fee?",
                history=[],
                correlation_id="corr-r9-r01-rev",
            )
        assert res_a.citation_verified is False
        assert res_a.abstained is True
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res_a.guardrail_flags
        assert "$500" not in res_a.answer and "$700" not in res_a.answer

        # Case B: Even on the final allowed step (_MAX_LLM_TOOL_STEPS - 1), revision failure fails closed
        tool_steps = [
            _make_completion(
                tool_calls=[
                    _make_tool_call(
                        f"call_rag_{i}",
                        "search_banking_knowledge",
                        json.dumps({"query": "outgoing domestic wire transfer fee"}),
                    )
                ]
            )
            for i in range(5)
        ]
        fake_client_b = MagicMock()
        fake_client_b.chat.completions.create = AsyncMock(
            side_effect=[*tool_steps, bad_draft, RuntimeError("revision timeout")]
        )
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client_b),
        ):
            res_b = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="What is the domestic wire fee?",
                history=[],
                correlation_id="corr-r9-r01-exc",
            )
        assert res_b.citation_verified is False
        assert res_b.abstained is True
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res_b.guardrail_flags
        assert "$500" not in res_b.answer

        # Case C: Composite turn with verified Account balance + hallucinated policy -> verified tool-only summary
        comp_step1 = _make_completion(
            tool_calls=[
                _make_tool_call("call_bal", "get_account_balance", json.dumps({"account_id": "ACC-A2"})),
                _make_tool_call("call_rag", "search_banking_knowledge", json.dumps({"query": "outgoing domestic wire transfer fee"})),
            ]
        )
        comp_bad = _make_completion(
            content="Your ACC-A2 balance is $1,820.00 and wire fee is $500.00 [POL-WIRE-002 | v2.0 | Domestic Wire Transfers | Effective 2026-07-01]."
        )
        fake_client_c = MagicMock()
        fake_client_c.chat.completions.create = AsyncMock(
            side_effect=[comp_step1, comp_bad, still_bad_revision]
        )
        with (
            patch("backend.orchestrator._has_real_llm_key", return_value=True),
            patch("backend.orchestrator.AsyncOpenAI", return_value=fake_client_c),
        ):
            res_c = await orch.handle_turn(
                cif_number="CIF10001",
                user_message="Check ACC-A2 balance and wire fee?",
                history=[],
                correlation_id="corr-r9-r01-comp",
            )
        assert res_c.citation_verified is False
        assert "FAIL_CLOSED_UNVERIFIED_OUTPUT" in res_c.guardrail_flags
        assert "ACC-A2" in res_c.answer and "1820.00" in res_c.answer
        assert "$500" not in res_c.answer and "$700" not in res_c.answer
    finally:
        await mcp_mgr.close()
