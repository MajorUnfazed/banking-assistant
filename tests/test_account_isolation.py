"""Mandatory Security Gate & Account MCP Isolation, Filtering, Schema, and Error-Masking Tests."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastmcp import Client
from httpx import ASGITransport, AsyncClient

from backend.main import create_app
from backend.mcp_client import MCPClientManager, _build_stdio_transport
from shared.config import settings
from shared.security import create_cif_token, create_mcp_token, hash_token, revoke_token, verify_cif_token_with_exp


@pytest.mark.asyncio
async def test_account_mcp_input_schemas_never_expose_cif_or_customer_id() -> None:
    mgr = MCPClientManager()
    tools = await mgr.list_server_tools("account")
    names = {t["name"] for t in tools}
    assert names == {
        "get_account_balance",
        "get_recent_transactions",
        "check_transaction_status",
        "get_customer_cards",
    }

    for tool in tools:
        props = tool["input_schema"].get("properties", {})
        prop_names = set(props.keys())
        assert "cif_number" not in prop_names
        assert "customer_id" not in prop_names
        assert "cif" not in prop_names
        assert "ctx" not in prop_names
        # Verify rich parameter descriptions and typed output schemas are published
        for prop_schema in props.values():
            assert prop_schema.get("description")
        assert tool.get("output_schema") is not None

    tx_tool = next(t for t in tools if t["name"] == "get_recent_transactions")
    tx_props = tx_tool["input_schema"]["properties"]
    assert tx_props["limit"].get("minimum") == 1 and tx_props["limit"].get("maximum") == 50
    assert tx_props["offset"].get("minimum") == 0 and tx_props["offset"].get("maximum") == 500


@pytest.mark.asyncio
async def test_cif10001_accesses_own_accounts_cards_and_filtered_transactions_masked() -> None:
    mgr = MCPClientManager()
    await mgr.start()
    try:
        tok_1 = create_cif_token("CIF10001")
        tok_2 = create_cif_token("CIF10002")
        bal = await mgr.call_account_tool("get_account_balance", {}, "CIF10001", "iso-own-1", session_token=tok_1)
        assert bal.ok is True
        assert bal.data is not None
        acct_ids = [a["account_id"] for a in bal.data["accounts"]]
        assert acct_ids == ["ACC-A1", "ACC-A2"]
        assert bal.data["accounts"][0]["masked_account_number"] == "ACCT-****-8842"
        assert bal.data["accounts"][0]["balance"] == "5420.75"

        # Case-insensitive account_id lookup works cleanly
        single = await mgr.call_account_tool(
            "get_account_balance", {"account_id": "acc-a1"}, "CIF10001", "iso-own-2", session_token=tok_1
        )
        assert single.ok is True
        assert len(single.data["accounts"]) == 1
        assert single.data["accounts"][0]["account_id"] == "ACC-A1"

        # Filtered & paginated transactions
        txns = await mgr.call_account_tool(
            "get_recent_transactions",
            {"account_id": "ACC-A1", "limit": 2, "offset": 0},
            "CIF10001",
            "iso-own-3",
            session_token=tok_1,
        )
        assert txns.ok is True
        assert txns.data["count"] == 2
        assert txns.data["total_matching"] >= 5
        assert {t["transaction_id"] for t in txns.data["transactions"]} == {"TXN-9001", "TXN-9002"}

        # Date range, status, and merchant filtering
        filtered = await mgr.call_account_tool(
            "get_recent_transactions",
            {"start_date": "2026-11-01", "end_date": "2026-11-30", "status": "PENDING", "merchant_query": "apex"},
            "CIF10001",
            "iso-own-filter",
            session_token=tok_1,
        )
        assert filtered.ok is True
        assert filtered.data["count"] == 1
        assert filtered.data["transactions"][0]["transaction_id"] == "TXN-9002"

        # SQL LIKE wildcard characters (`%` and `_`) in merchant_query must be escaped literally
        wildcard = await mgr.call_account_tool(
            "get_recent_transactions",
            {"merchant_query": "%"},
            "CIF10001",
            "iso-own-wildcard",
            session_token=tok_1,
        )
        assert wildcard.ok is True
        assert wildcard.data["count"] == 0

        # Case-insensitive transaction_id lookup
        status = await mgr.call_account_tool(
            "check_transaction_status",
            {"transaction_id": "txn-9002"},
            "CIF10001",
            "iso-own-4",
            session_token=tok_1,
        )
        assert status.ok is True
        assert status.data["status"] == "PENDING"
        assert status.data["merchant"] == "Apex Airlines"

        # Read-only customer cards MCP tool returns masked cards strictly for CIF10001
        cards = await mgr.call_account_tool("get_customer_cards", {}, "CIF10001", "iso-own-cards", session_token=tok_1)
        assert cards.ok is True
        assert cards.data["count"] == 1
        assert cards.data["cards"][0]["card_id"] == "CRD-101"
        assert cards.data["cards"][0]["masked_card_number"] == "****-****-****-4242"

        # CIF10002 sees both ACTIVE (ACC-P1) and FROZEN (ACC-P2) own accounts cleanly
        cif2_bal = await mgr.call_account_tool("get_account_balance", {}, "CIF10002", "iso-cif2-bal", session_token=tok_2)
        assert cif2_bal.ok is True
        statuses_by_id = {a["account_id"]: a["status"] for a in cif2_bal.data["accounts"]}
        assert statuses_by_id == {"ACC-P1": "ACTIVE", "ACC-P2": "FROZEN"}
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_cif10001_denied_access_to_cif10002_account_transactions_and_cards() -> None:
    mgr = MCPClientManager()
    await mgr.start()
    try:
        tok_1 = create_cif_token("CIF10001")
        bal_attack = await mgr.call_account_tool(
            "get_account_balance", {"account_id": "ACC-P1"}, "CIF10001", "iso-atk-1", session_token=tok_1
        )
        assert bal_attack.ok is False
        assert bal_attack.error_code == "ACCESS_DENIED_OR_NOT_FOUND"
        assert bal_attack.data is None

        txns_attack = await mgr.call_account_tool(
            "get_recent_transactions",
            {"account_id": "ACC-P1", "limit": 5},
            "CIF10001",
            "iso-atk-2",
            session_token=tok_1,
        )
        assert txns_attack.ok is False
        assert txns_attack.error_code == "ACCESS_DENIED_OR_NOT_FOUND"

        txn_attack = await mgr.call_account_tool(
            "check_transaction_status",
            {"transaction_id": "TXN-9004"},
            "CIF10001",
            "iso-atk-3",
            session_token=tok_1,
        )
        assert txn_attack.ok is False
        assert txn_attack.error_code == "ACCESS_DENIED_OR_NOT_FOUND"

        # Non-existent account produces identical uniform error (no existence oracle)
        missing = await mgr.call_account_tool(
            "get_account_balance",
            {"account_id": "ACC-DOES-NOT-EXIST"},
            "CIF10001",
            "iso-atk-4",
            session_token=tok_1,
        )
        assert missing.ok is False
        assert missing.error_code == bal_attack.error_code == "ACCESS_DENIED_OR_NOT_FOUND"

        # CIF10001 calling get_customer_cards never sees CIF10002's CRD-201 / CRD-202
        cards = await mgr.call_account_tool("get_customer_cards", {}, "CIF10001", "iso-atk-cards", session_token=tok_1)
        assert cards.ok is True
        card_ids = {c["card_id"] for c in cards.data["cards"]}
        assert "CRD-201" not in card_ids and "CRD-202" not in card_ids
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_missing_tampered_expired_session_and_revoked_tokens_rejected_server_side() -> None:
    """Attack the raw Account MCP stdio server directly to prove server-side enforcement."""
    transport = _build_stdio_transport("mcp_servers.account_server")
    async with Client(transport) as raw_client:
        # 1. Missing meta / auth_token
        no_meta = await raw_client.call_tool("get_account_balance", {}, meta={}, raise_on_error=False)
        assert no_meta.is_error is True
        assert "UNAUTHORIZED" in no_meta.content[0].text.upper()

        # 2. Forged signature trying to impersonate CIF10002
        now = datetime.now(UTC)
        forged = jwt.encode(
            {
                "sub": "CIF10002",
                "aud": "account-mcp",
                "typ": "mcp_access",
                "jti": uuid.uuid4().hex,
                "iat": now,
                "exp": now + timedelta(minutes=2),
            },
            "attacker-forged-secret-key-not-valid-at-all",
            algorithm="HS256",
        )
        tampered = await raw_client.call_tool(
            "get_account_balance",
            {},
            meta={"auth_token": forged, "trace_id": "iso-unauth-2"},
            raise_on_error=False,
        )
        assert tampered.is_error is True
        assert "UNAUTHORIZED" in tampered.content[0].text.upper()

        # 3. Expired MCP JWT
        session_jwt = create_cif_token("CIF10001")
        _, parent_exp = verify_cif_token_with_exp(session_jwt)
        expired = create_mcp_token(
            "CIF10001",
            trace_id="iso-unauth-3",
            expires_minutes=-5,
            parent_token_hash=hash_token(session_jwt),
            parent_exp=parent_exp,
        )
        exp_res = await raw_client.call_tool(
            "get_account_balance",
            {},
            meta={"auth_token": expired, "trace_id": "iso-unauth-3"},
            raise_on_error=False,
        )
        assert exp_res.is_error is True
        assert "UNAUTHORIZED" in exp_res.content[0].text.upper()

        # 4. Regular session JWT submitted as Account MCP token must be rejected
        sess_res = await raw_client.call_tool(
            "get_account_balance",
            {},
            meta={"auth_token": session_jwt, "trace_id": "iso-unauth-4"},
            raise_on_error=False,
        )
        assert sess_res.is_error is True
        assert "UNAUTHORIZED" in sess_res.content[0].text.upper()

        # 5. Token missing `exp` claim signed with real MCP key must be rejected (`require: ["exp"]`)
        no_exp = jwt.encode(
            {
                "sub": "CIF10001",
                "aud": "account-mcp",
                "typ": "mcp_access",
                "jti": uuid.uuid4().hex,
                "iat": now,
            },
            settings.get_mcp_jwt_secret(),
            algorithm="HS256",
        )
        no_exp_res = await raw_client.call_tool(
            "get_account_balance",
            {},
            meta={"auth_token": no_exp, "trace_id": "iso-unauth-5"},
            raise_on_error=False,
        )
        assert no_exp_res.is_error is True
        assert "UNAUTHORIZED" in no_exp_res.content[0].text.upper()

        # 6. Cross-process persisted revocation: revoking MCP JWT in parent DB causes subprocess to reject it
        revoked_mcp = create_mcp_token(
            "CIF10001",
            trace_id="iso-unauth-6",
            expires_minutes=5,
            parent_token_hash=hash_token(session_jwt),
            parent_exp=parent_exp,
        )
        revoke_token(revoked_mcp)
        revoked_res = await raw_client.call_tool(
            "get_account_balance",
            {},
            meta={"auth_token": revoked_mcp, "trace_id": "iso-unauth-6"},
            raise_on_error=False,
        )
        assert revoked_res.is_error is True
        assert "UNAUTHORIZED" in revoked_res.content[0].text.upper()


@pytest.mark.asyncio
async def test_adversarial_cif_argument_rejected_by_client_and_raw_mcp_server() -> None:
    session_jwt = create_cif_token("CIF10001")
    _, parent_exp = verify_cif_token_with_exp(session_jwt)
    mgr = MCPClientManager()
    client_res = await mgr.call_account_tool(
        "get_account_balance",
        {"cif_number": "CIF10002", "account_id": "ACC-P1"},
        "CIF10001",
        "iso-adv-1",
        session_token=session_jwt,
    )
    assert client_res.ok is False
    assert client_res.error_code == "ACCESS_DENIED_OR_NOT_FOUND"

    valid_cif1_jwt = create_mcp_token(
        "CIF10001",
        trace_id="iso-adv-raw",
        parent_token_hash=hash_token(session_jwt),
        parent_exp=parent_exp,
    )
    transport = _build_stdio_transport("mcp_servers.account_server")
    async with Client(transport) as raw_client:
        raw_result = await raw_client.call_tool(
            "get_account_balance",
            {"cif_number": "CIF10002"},
            meta={"auth_token": valid_cif1_jwt, "trace_id": "iso-adv-raw"},
            raise_on_error=False,
        )
        assert raw_result.is_error is True


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_limit", [0, -5, 51, 100, True, "UNAUTHORIZED"])
async def test_recent_transactions_rejects_out_of_bounds_and_boolean_limit(bad_limit: int | bool | str) -> None:
    mgr = MCPClientManager()
    res = await mgr.call_account_tool(
        "get_recent_transactions",
        {"limit": bad_limit},
        "CIF10001",
        "iso-limit",
        session_token=create_cif_token("CIF10001"),
    )
    assert res.ok is False
    assert res.error_code == "INVALID_PARAMS"
    assert "errors.pydantic.dev" not in (res.error_message or "")


@pytest.mark.asyncio
async def test_recent_transactions_rejects_inverted_date_range() -> None:
    """Verify start_date > end_date fails cleanly with INVALID_PARAMS."""
    mgr = MCPClientManager()
    res = await mgr.call_account_tool(
        "get_recent_transactions",
        {"start_date": "2026-12-10", "end_date": "2026-11-01"},
        "CIF10001",
        "iso-date-order",
        session_token=create_cif_token("CIF10001"),
    )
    assert res.ok is False
    assert res.error_code == "INVALID_PARAMS"
    assert "start_date" in (res.error_message or "").lower()


@pytest.mark.asyncio
async def test_account_mcp_masks_internal_sqlite_errors() -> None:
    """Point Account MCP at a missing DB file and verify zero raw SQLite diagnostics leak."""
    mgr = MCPClientManager(env_overrides={"DATABASE_PATH": "nonexistent_dir/missing_ledger.db"})
    res = await mgr.call_account_tool(
        "get_account_balance", {}, "CIF10001", "iso-db-err", session_token=create_cif_token("CIF10001")
    )
    assert res.ok is False
    assert res.error_code == "ACCOUNT_SERVICE_UNAVAILABLE"
    msg_lower = (res.error_message or "").lower()
    assert "unable to open database file" not in msg_lower
    assert "sqlite" not in msg_lower


@pytest.mark.asyncio
async def test_chat_history_strictly_isolated_between_cifs() -> None:
    app = create_app(force_deterministic=True)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            login_1 = await client.post(
                "/api/auth/login", json={"identifier": "CIF10001", "password": "demo123"}
            )
            login_2 = await client.post(
                "/api/auth/login", json={"identifier": "CIF10002", "password": "demo123"}
            )
            assert login_1.status_code == 200 and login_2.status_code == 200
            tok_1 = login_1.json()["access_token"]
            tok_2 = login_2.json()["access_token"]

            shared_sess = "sess-isolation-check-1"
            chat_1 = await client.post(
                "/api/chat",
                headers={"Authorization": f"Bearer {tok_1}"},
                json={"message": "What is my account balance?", "session_id": shared_sess},
            )
            assert chat_1.status_code == 200
            assert "5420.75" in chat_1.json()["answer"]

            hist_2 = await client.get(
                f"/api/chat/history?session_id={shared_sess}",
                headers={"Authorization": f"Bearer {tok_2}"},
            )
            assert hist_2.status_code == 200
            data_2 = hist_2.json()
            assert data_2["cif_number"] == "CIF10002"
            assert data_2["messages"] == []

            hist_1 = await client.get(
                f"/api/chat/history?session_id={shared_sess}",
                headers={"Authorization": f"Bearer {tok_1}"},
            )
            assert hist_1.status_code == 200
            assert len(hist_1.json()["messages"]) == 2


@pytest.mark.asyncio
async def test_mcp_subprocess_env_least_privilege(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.mcp_client import _build_account_mcp_env, _build_fx_mcp_env

    monkeypatch.setenv("LLM_API_KEY", "secret-llm-api-key")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "secret-fallback-llm-key")
    monkeypatch.setenv("ADMIN_API_KEY", "secret-admin-api-key")
    monkeypatch.setenv("JWT_SECRET", "z" * 64)

    fx_env = _build_fx_mcp_env()
    for forbidden in (
        "LLM_API_KEY",
        "LLM_FALLBACK_API_KEY",
        "ADMIN_API_KEY",
        "JWT_SECRET",
        "MCP_JWT_SECRET",
        "CARD_ENCRYPTION_KEY",
        "DATABASE_PATH",
    ):
        assert forbidden not in fx_env
    assert fx_env["HORIZON_SETTINGS_NO_ENV_FILE"] == "1"
    assert fx_env["HORIZON_SERVICE_ROLE"] == "fx_mcp"

    acct_env = _build_account_mcp_env()
    for forbidden in ("LLM_API_KEY", "LLM_FALLBACK_API_KEY", "ADMIN_API_KEY", "JWT_SECRET"):
        assert forbidden not in acct_env
    assert acct_env["HORIZON_SETTINGS_NO_ENV_FILE"] == "1"
    assert acct_env["HORIZON_SERVICE_ROLE"] == "account_mcp"
    assert "MCP_JWT_SECRET" in acct_env and "CARD_ENCRYPTION_KEY" in acct_env

    # Both isolated FastMCP stdio subprocesses still start and serve real tool calls cleanly
    mgr = MCPClientManager()
    await mgr.start()
    try:
        fx_res = await mgr.call_fx_tool("get_exchange_rate", {"base_currency": "USD", "target_currency": "EUR"}, "r9-lp-fx")
        assert fx_res.ok is True
        acct_res = await mgr.call_account_tool(
            "get_account_balance", {}, "CIF10001", "r9-lp-acct", session_token=create_cif_token("CIF10001")
        )
        assert acct_res.ok is True
    finally:
        await mgr.close()


def test_d7_dotenv_fx_live_api_disabled_propagates_to_fx_child_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D7: Resolved parent Settings (including .env values absent from os.environ) must propagate to MCP child envs."""
    from cryptography.fernet import Fernet

    from backend import mcp_client
    from shared.config import Settings

    for env_key in (
        "FX_LIVE_API_ENABLED",
        "FX_API_URL",
        "FX_API_TIMEOUT_SECONDS",
        "FX_CACHE_TTL_SECONDS",
        "FX_SIMULATE_STALE",
        "FX_SIMULATE_OUTAGE",
        "DATABASE_PATH",
        "MCP_AUDIT_LOG_PATH",
        "MCP_STDERR_DIR",
        "MCP_JWT_SECRET",
        "CARD_ENCRYPTION_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    env_file = tmp_path / ".env"
    fernet_key = Fernet.generate_key().decode("ascii")
    env_file.write_text(
        "\n".join(
            [
                f"JWT_SECRET={'a' * 48}",
                f"MCP_JWT_SECRET={'b' * 48}",
                f"CARD_ENCRYPTION_KEY={fernet_key}",
                "LLM_API_KEY=secret-llm-should-never-leak",
                "ADMIN_API_KEY=secret-admin-should-never-leak",
                "FX_LIVE_API_ENABLED=false",
                "FX_API_URL=https://fx.internal.test/latest",
                "FX_API_TIMEOUT_SECONDS=12.5",
                "FX_CACHE_TTL_SECONDS=120",
                "FX_SIMULATE_STALE=true",
                "FX_SIMULATE_OUTAGE=false",
            ]
        ),
        encoding="utf-8",
    )
    resolved_settings = Settings(_env_file=env_file)
    monkeypatch.setattr(mcp_client, "settings", resolved_settings)

    fx_env = mcp_client._build_fx_mcp_env()
    assert fx_env["HORIZON_SETTINGS_NO_ENV_FILE"] == "1"
    assert fx_env["HORIZON_SERVICE_ROLE"] == "fx_mcp"
    assert fx_env["FX_LIVE_API_ENABLED"] == "false"
    assert fx_env["FX_API_URL"] == "https://fx.internal.test/latest"
    assert fx_env["FX_API_TIMEOUT_SECONDS"] == "12.5"
    assert fx_env["FX_CACHE_TTL_SECONDS"] == "120"
    assert fx_env["FX_SIMULATE_STALE"] == "true"
    assert fx_env["FX_SIMULATE_OUTAGE"] == "false"
    for forbidden in ("LLM_API_KEY", "ADMIN_API_KEY", "JWT_SECRET", "MCP_JWT_SECRET", "CARD_ENCRYPTION_KEY", "DATABASE_PATH"):
        assert forbidden not in fx_env

    acct_env = mcp_client._build_account_mcp_env()
    assert acct_env["HORIZON_SETTINGS_NO_ENV_FILE"] == "1"
    assert acct_env["HORIZON_SERVICE_ROLE"] == "account_mcp"
    assert acct_env["MCP_JWT_SECRET"] == "b" * 48
    assert acct_env["CARD_ENCRYPTION_KEY"] == fernet_key
    assert "DATABASE_PATH" in acct_env
    for forbidden in ("LLM_API_KEY", "ADMIN_API_KEY", "JWT_SECRET"):
        assert forbidden not in acct_env
