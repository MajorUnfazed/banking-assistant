"""FX MCP Server protocol discovery, Decimal/ISO-4217 precision, caching, live fallback, and validation tests."""

import asyncio
import json
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.mcp_client import MCPClientManager
from mcp_servers import fx_server
from shared.config import settings
from shared.security import mask_sensitive_text


@pytest.mark.asyncio
async def test_fx_mcp_tool_discovery_and_schemas() -> None:
    mgr = MCPClientManager()
    tools = await mgr.list_server_tools("fx")
    by_name = {t["name"]: t for t in tools}
    assert set(by_name.keys()) == {"get_exchange_rate", "convert_currency", "list_supported_currencies"}

    rate_props = by_name["get_exchange_rate"]["input_schema"]["properties"]
    assert set(rate_props.keys()) == {"base_currency", "target_currency"}
    assert all(p.get("description") for p in rate_props.values())

    conv_props = by_name["convert_currency"]["input_schema"]["properties"]
    assert set(conv_props.keys()) == {"amount", "from_currency", "to_currency"}
    assert all(p.get("description") for p in conv_props.values())
    assert by_name["convert_currency"].get("output_schema") is not None


@pytest.mark.asyncio
async def test_fx_exchange_rate_exact_decimal_and_metadata() -> None:
    mgr = MCPClientManager()
    res = await mgr.call_fx_tool(
        "get_exchange_rate",
        {"base_currency": "usd", "target_currency": "eur"},
        trace_id="fx-test-1",
    )
    assert res.ok is True
    assert res.data is not None
    assert res.data["base_currency"] == "USD"
    assert res.data["target_currency"] == "EUR"
    assert res.data["rate"] == "0.920000"
    assert res.data["is_stale"] is False
    assert res.data["timestamp"].endswith("Z")
    assert "Synthetic" in res.data["source"]


@pytest.mark.asyncio
async def test_fx_convert_currency_exact_decimal_rounding_jpy_zero_dp_and_numeric_amount() -> None:
    mgr = MCPClientManager()
    await mgr.start()
    try:
        # 1 EUR -> USD = 1 / 0.92 = 1.086957; 100.01 * 1.086957 = 108.71
        res = await mgr.call_fx_tool(
            "convert_currency",
            {"amount": "100.01", "from_currency": "EUR", "to_currency": "USD"},
            trace_id="fx-test-2",
        )
        assert res.ok is True
        assert res.data["rate"] == "1.086957"
        assert res.data["converted_amount"] == "108.71"
        assert Decimal(res.data["converted_amount"]) == Decimal("108.71")

        # Numeric JSON amount (int) accepted cleanly AND JPY formatted to 0 ISO-4217 decimal places!
        jpy_res = await mgr.call_fx_tool(
            "convert_currency",
            {"amount": 100, "from_currency": "USD", "to_currency": "JPY"},
            trace_id="fx-test-jpy",
        )
        assert jpy_res.ok is True
        assert jpy_res.data["original_amount"] == "100.00"
        assert jpy_res.data["converted_amount"] == "15240"
        assert "." not in jpy_res.data["converted_amount"]

        # 10+ digit FX output is NEVER corrupted by PII mobile masking regex
        big_jpy = await mgr.call_fx_tool(
            "convert_currency",
            {"amount": 10000000, "from_currency": "USD", "to_currency": "JPY"},
            trace_id="fx-test-big",
        )
        assert big_jpy.ok is True
        rendered = f"{big_jpy.data['original_amount']} USD = {big_jpy.data['converted_amount']} JPY"
        assert mask_sensitive_text(rendered) == rendered

        # Supported currencies discovery tool
        currs = await mgr.call_fx_tool("list_supported_currencies", {}, trace_id="fx-test-currs")
        assert currs.ok is True
        assert currs.data["count"] == 10
        jpy_entry = next(c for c in currs.data["currencies"] if c["code"] == "JPY")
        assert jpy_entry["minor_units"] == 0
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_fx_in_memory_ttl_cache_hit_across_persistent_session() -> None:
    mgr = MCPClientManager()
    await mgr.start()
    try:
        first = await mgr.call_fx_tool(
            "get_exchange_rate",
            {"base_currency": "USD", "target_currency": "GBP"},
            trace_id="fx-cache-1",
        )
        second = await mgr.call_fx_tool(
            "get_exchange_rate",
            {"base_currency": "USD", "target_currency": "GBP"},
            trace_id="fx-cache-2",
        )
        assert first.ok and second.ok
        assert first.data["cache_hit"] is False
        assert second.data["cache_hit"] is True
        assert first.data["rate"] == second.data["rate"] == "0.790000"
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_fx_stale_data_simulation_flag_and_state_file_override() -> None:
    mgr = MCPClientManager(env_overrides={"FX_SIMULATE_STALE": "true"})
    res = await mgr.call_fx_tool(
        "convert_currency",
        {"amount": "250", "from_currency": "USD", "to_currency": "INR"},
        trace_id="fx-stale-1",
    )
    assert res.ok is True
    assert res.data is not None
    assert res.data["is_stale"] is True
    assert res.data["warning"] is not None
    assert "STALE" in res.data["warning"]

    # Explicit state file setting simulate_stale=False overrides FX_SIMULATE_STALE=true env var
    state_path = settings.resolve_path(settings.fx_state_path)
    state_path.write_text(json.dumps({"simulate_stale": False, "simulate_outage": False}), encoding="utf-8")
    res_cleared = await mgr.call_fx_tool(
        "get_exchange_rate",
        {"base_currency": "USD", "target_currency": "EUR"},
        trace_id="fx-stale-clear",
    )
    assert res_cleared.ok is True
    assert res_cleared.data["is_stale"] is False


@pytest.mark.asyncio
async def test_fx_outage_simulation_via_state_file() -> None:
    state_path = settings.resolve_path(settings.fx_state_path)
    state_path.write_text(json.dumps({"simulate_stale": False, "simulate_outage": True}), encoding="utf-8")

    mgr = MCPClientManager()
    res = await mgr.call_fx_tool(
        "get_exchange_rate",
        {"base_currency": "USD", "target_currency": "EUR"},
        trace_id="fx-outage-1",
    )
    assert res.ok is False
    assert res.error_code == "FX_SERVICE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_fx_live_provider_fetch_and_offline_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify live ECB fetch, honest AED attribution, warm stale fallback, and cold-cache offline staleness."""
    from datetime import UTC, datetime

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    today_iso = datetime.now(UTC).date().isoformat()

    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json.return_value = {"base": "USD", "date": today_iso, "rates": {"EUR": 0.9123, "JPY": 150.5}}

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.get = AsyncMock(return_value=fake_resp)

    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        rate, _raw, _ts, source, is_stale, cache_hit = await fx_server._lookup_rate("USD", "EUR")
        assert rate == Decimal("0.912300")
        assert "Frankfurter" in source
        assert is_stale is False
        assert cache_hit is False

        # Non-ECB pegged currency (AED) must NEVER be falsely attributed to live ECB (including AED/AED identity)
        _aed_rate, _aed_raw, _aed_ts, aed_source, aed_stale, _ = await fx_server._lookup_rate("USD", "AED")
        assert "ECB" not in aed_source and "Frankfurter" not in aed_source
        assert "Pegged" in aed_source or "Reference" in aed_source
        assert aed_stale is False

        _id_rate, _id_raw, _id_ts, aed_id_source, aed_id_stale, _ = await fx_server._lookup_rate("AED", "AED")
        assert _id_rate == Decimal("1.000000")
        assert "ECB" not in aed_id_source and "Frankfurter" not in aed_id_source
        assert aed_id_stale is False

    # Corrupt upstream payload (zero/negative rate) must fall back cleanly instead of DivisionByZero
    fx_server.clear_fx_cache()
    bad_resp = MagicMock()
    bad_resp.raise_for_status = MagicMock()
    bad_resp.json.return_value = {"base": "USD", "date": today_iso, "rates": {"EUR": 0, "GBP": -0.5}}
    mock_client.get = AsyncMock(return_value=bad_resp)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        safe_rate, _r, _t, safe_src, safe_stale, _ = await fx_server._lookup_rate("EUR", "USD")
        assert safe_rate > Decimal("0")
        assert "Offline Fallback" in safe_src
        assert safe_stale is True

    # Re-populate warm live cache before testing warm-cache stale fallback
    fx_server.clear_fx_cache()
    mock_client.get = AsyncMock(return_value=fake_resp)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        await fx_server._lookup_rate("USD", "EUR")

    # Warm-cache network failure after TTL expires: falls back to cached live rate marked STALE
    fx_server._RATE_CACHE.clear()
    monkeypatch.setenv("FX_CACHE_TTL_SECONDS", "0")
    mock_client.get = AsyncMock(side_effect=RuntimeError("DNS failure"))
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        rate2, _raw2, _ts2, source2, is_stale2, _ = await fx_server._lookup_rate("USD", "EUR")
        assert rate2 == Decimal("0.912300")
        assert "Stale Fallback" in source2
        assert is_stale2 is True

    # Cold-cache network failure: MUST return is_stale=True and NOT cache synthetic fallback
    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_CACHE_TTL_SECONDS", "300")
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _rate3, _raw3, _ts3, source3, is_stale3, _ = await fx_server._lookup_rate("USD", "EUR")
        assert "Offline Fallback" in source3
        assert is_stale3 is True
        assert ("USD", "EUR") not in fx_server._RATE_CACHE

    fx_server.clear_fx_cache()


@pytest.mark.asyncio
async def test_mcp_client_timeout_recycles_persistent_worker_without_retry_amplification() -> None:
    """Exercise the REAL `_PersistentServerWorker` timeout-recycle path without retry amplification."""
    created_clients: list[Any] = []
    call_attempts = 0
    closed_count = 0

    class _FakeHangingClient:
        def __init__(self, _transport: Any) -> None:
            created_clients.append(self)

        async def __aenter__(self) -> "_FakeHangingClient":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            nonlocal closed_count
            closed_count += 1

        async def call_tool(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal call_attempts
            call_attempts += 1
            await asyncio.sleep(5.0)

    mgr = MCPClientManager(call_timeout_seconds=0.05, client_factory=_FakeHangingClient)
    await mgr.start()
    try:
        res = await mgr.call_fx_tool("get_exchange_rate", {"base_currency": "USD", "target_currency": "EUR"}, "t-out")
        assert res.ok is False
        assert res.error_code == "FX_SERVICE_UNAVAILABLE"
        assert "timed out" in (res.error_message or "").lower()
        assert call_attempts == 1
        # Wedged client was closed inside the worker task immediately after timeout
        assert closed_count >= 1
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_mcp_persistent_worker_reconnects_after_transport_crash() -> None:
    """Exercise the REAL `_PersistentServerWorker` crash-reconnect recovery path inside its owner task."""
    attempts = 0
    opened = 0

    class _FakeFlakyClient:
        def __init__(self, _transport: Any) -> None:
            self._idx = opened

        async def __aenter__(self) -> "_FakeFlakyClient":
            nonlocal opened
            opened += 1
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def call_tool(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionResetError("Simulated stdio subprocess crash")
            return MagicMock(
                is_error=False,
                data={"base_currency": "USD", "target_currency": "EUR", "rate": "0.920000"},
                structured_content=None,
                content=[],
            )

    mgr = MCPClientManager(call_timeout_seconds=1.0, client_factory=_FakeFlakyClient)
    await mgr.start()
    try:
        res = await mgr.call_fx_tool("get_exchange_rate", {"base_currency": "USD", "target_currency": "EUR"}, "t-crash")
        assert res.ok is True
        assert res.data["rate"] == "0.920000"
        assert attempts == 2
        assert opened >= 3  # initial fx+account (2) + 1 fx reconnect
    finally:
        await mgr.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "args", "expected_code"),
    [
        ("get_exchange_rate", {"base_currency": "US", "target_currency": "EUR"}, "INVALID_CURRENCY"),
        ("get_exchange_rate", {"base_currency": "USD", "target_currency": "XYZ"}, "INVALID_CURRENCY"),
        ("convert_currency", {"amount": "-50", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "0", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "0.001", "from_currency": "USD", "to_currency": "JPY"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "0.5", "from_currency": "JPY", "to_currency": "USD"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "10.123", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "1,2,3", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "1_000", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "abc", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "NaN", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
        ("convert_currency", {"amount": "9999999999", "from_currency": "USD", "to_currency": "EUR"}, "INVALID_AMOUNT"),
    ],
)
async def test_fx_invalid_inputs_rejected(tool_name: str, args: dict[str, str], expected_code: str) -> None:
    mgr = MCPClientManager()
    res = await mgr.call_fx_tool(tool_name, args, trace_id="fx-invalid")
    assert res.ok is False
    assert res.error_code == expected_code


@pytest.mark.asyncio
async def test_fx_identity_pair_does_not_misattribute_to_live_ecb(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same-currency short-circuit under FX_LIVE_API_ENABLED=true must not claim live ECB network attribution."""
    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    rate, _raw, _ts, source, is_stale, _hit = await fx_server._lookup_rate("USD", "USD")
    assert rate == Decimal("1.000000")
    assert is_stale is False
    assert "ECB" not in source and "Frankfurter" not in source and "Live" not in source


@pytest.mark.asyncio
async def test_fx_stale_observation_date_marks_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")

    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json.return_value = {"base": "USD", "date": "2024-01-02", "rates": {"EUR": 0.91, "JPY": 150.5}}

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.get = AsyncMock(return_value=fake_resp)

    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        rate, _raw, ts, source, is_stale, _hit, warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert rate == Decimal("0.910000")
        assert is_stale is True
        assert source == fx_server.FX_LIVE_STALE_OBSERVATION_SOURCE
        assert ts.strftime("%Y-%m-%d") == "2024-01-02"
        assert warn is not None and "2024-01-02" in warn
        assert ("USD", "EUR") not in fx_server._RATE_CACHE
        assert fx_server._LIVE_TABLE_CACHE is None


@pytest.mark.asyncio
async def test_fx_partial_provider_missing_eur_uses_offline_stale_not_pegged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    today_iso = datetime.now(UTC).date().isoformat()

    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json.return_value = {"base": "USD", "date": today_iso, "rates": {"JPY": 150.5}}

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.get = AsyncMock(return_value=fake_resp)

    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _r_eur, _raw, _ts, src_eur, stale_eur, _hit, warn_eur = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert src_eur == fx_server.FX_OFFLINE_FALLBACK_SOURCE
        assert stale_eur is True
        assert warn_eur is not None and "EUR" in warn_eur
        assert ("USD", "EUR") not in fx_server._RATE_CACHE

        _r_aed, _raw_a, _ts_a, src_aed, stale_aed, _hit_a, _warn_a = await fx_server._lookup_rate_with_meta(
            "USD", "AED"
        )
        assert src_aed == fx_server.FX_PEGGED_REFERENCE_SOURCE
        assert stale_aed is False


@pytest.mark.asyncio
async def test_fx_rejects_missing_date_future_date_and_wrong_base(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    today = datetime.now(UTC).date()
    today_iso = today.isoformat()
    future_iso = (today + timedelta(days=30)).isoformat()
    old_iso = (today - timedelta(days=10)).isoformat()

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    for bad_payload in (
        {"base": "USD", "rates": {"EUR": 0.92}},
        {"base": "USD", "date": "not-a-date", "rates": {"EUR": 0.92}},
        {"base": "USD", "date": future_iso, "rates": {"EUR": 0.92}},
        {"base": "EUR", "date": today_iso, "rates": {"USD": 1.08}},
    ):
        fx_server.clear_fx_cache()
        bad_resp = MagicMock()
        bad_resp.raise_for_status = MagicMock()
        bad_resp.json.return_value = bad_payload
        mock_client.get = AsyncMock(return_value=bad_resp)
        with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
            _r, _raw, _ts, src, is_stale, _hit, _warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
            assert src == fx_server.FX_OFFLINE_FALLBACK_SOURCE
            assert is_stale is True
            assert ("USD", "EUR") not in fx_server._RATE_CACHE
            assert fx_server._LIVE_TABLE_CACHE is None

    # Valid contract with old observation date (>5 days) returns FX_LIVE_STALE_OBSERVATION_SOURCE (uncached)
    fx_server.clear_fx_cache()
    stale_obs_resp = MagicMock()
    stale_obs_resp.raise_for_status = MagicMock()
    stale_obs_resp.json.return_value = {"base": "USD", "date": old_iso, "rates": {"EUR": 0.91}}
    mock_client.get = AsyncMock(return_value=stale_obs_resp)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        r_old, _raw, _ts, src_old, is_stale_old, _hit, _warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert r_old == Decimal("0.910000")
        assert src_old == fx_server.FX_LIVE_STALE_OBSERVATION_SOURCE
        assert is_stale_old is True
        assert fx_server._LIVE_TABLE_CACHE is None

    # Warm-cache outage fallback expires after MAX_STALE_CACHE_AGE_SECONDS (24h)
    fx_server.clear_fx_cache()
    aged_ts = datetime.now(UTC) - timedelta(seconds=fx_server.MAX_STALE_CACHE_AGE_SECONDS + 60)
    fx_server._LIVE_TABLE_CACHE = (dict(fx_server.USD_BASE_RATES), {"USD", "EUR"}, aged_ts, today_iso)
    monkeypatch.setenv("FX_CACHE_TTL_SECONDS", "0")
    mock_client.get = AsyncMock(side_effect=RuntimeError("network down"))
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _r_exp, _raw, _ts, src_exp, is_stale_exp, _hit, _warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert src_exp == fx_server.FX_OFFLINE_FALLBACK_SOURCE
        assert is_stale_exp is True


@pytest.mark.asyncio
async def test_d7_rejects_corrupted_usd_base_rate_compact_date_and_tomorrow_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject non-unit USD in rates map, compact YYYYMMDD dates, and tomorrow (+1d) future dates."""
    from datetime import UTC, datetime, timedelta

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    today = datetime.now(UTC).date()
    today_iso = today.isoformat()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()
    compact_today = today.strftime("%Y%m%d")

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    for bad_payload in (
        {"base": "USD", "date": today_iso, "rates": {"USD": 2, "EUR": 0.90}},
        {"base": "USD", "date": compact_today, "rates": {"EUR": 0.90}},
        {"base": "USD", "date": tomorrow_iso, "rates": {"EUR": 0.90}},
    ):
        fx_server.clear_fx_cache()
        bad_resp = MagicMock()
        bad_resp.raise_for_status = MagicMock()
        bad_resp.json.return_value = bad_payload
        mock_client.get = AsyncMock(return_value=bad_resp)
        with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
            rate, _raw, _ts, src, is_stale, _hit, _warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
            assert src == fx_server.FX_OFFLINE_FALLBACK_SOURCE
            assert is_stale is True
            assert rate == fx_server.USD_BASE_RATES["EUR"]
            assert ("USD", "EUR") not in fx_server._RATE_CACHE
            assert fx_server._LIVE_TABLE_CACHE is None


@pytest.mark.asyncio
async def test_d5_raw_json_decimal_parsing_rejects_tiny_usd_drift_and_preserves_eur_rounding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D5: Raw JSON must be parsed with Decimal so tiny float drift cannot slip past validation."""
    from datetime import UTC, datetime

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    monkeypatch.setenv("FX_CACHE_TTL_SECONDS", "0")
    today_iso = datetime.now(UTC).date().isoformat()

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    # 1.0000000000000001 parses to float 1.0 under resp.json(), hiding corrupted USD base
    bad_raw = f'{{"base":"USD","date":"{today_iso}","rates":{{"USD":1.0000000000000001,"EUR":0.92}}}}'
    bad_resp = MagicMock()
    bad_resp.raise_for_status = MagicMock()
    bad_resp.text = bad_raw
    bad_resp.json.return_value = json.loads(bad_raw)
    mock_client.get = AsyncMock(return_value=bad_resp)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _rate, _raw, _ts, src, is_stale, _hit, _warn = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert src == fx_server.FX_OFFLINE_FALLBACK_SOURCE
        assert is_stale is True

    # 0.92499999999999999 parses to float 0.925 (rounds to 0.93) instead of exact Decimal (rounds to 0.92)
    fx_server.clear_fx_cache()
    good_raw = f'{{"base":"USD","date":"{today_iso}","rates":{{"USD":1,"EUR":0.92499999999999999}}}}'
    good_resp = MagicMock()
    good_resp.raise_for_status = MagicMock()
    good_resp.text = good_raw
    good_resp.json.return_value = json.loads(good_raw)
    mock_client.get = AsyncMock(return_value=good_resp)
    convert_fn = getattr(fx_server.convert_currency, "fn", fx_server.convert_currency)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        conv_out = await convert_fn(MagicMock(), amount="1.00", from_currency="USD", to_currency="EUR")
        assert conv_out.source == fx_server.FX_LIVE_SOURCE
        assert conv_out.converted_amount == "0.92"


@pytest.mark.asyncio
async def test_d6_large_ttl_cannot_bypass_24h_cache_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D6: Cache entries older than 24h must never be served as fresh even if FX_CACHE_TTL_SECONDS > 86400."""
    from datetime import UTC, datetime, timedelta

    fx_server.clear_fx_cache()
    monkeypatch.setenv("FX_LIVE_API_ENABLED", "true")
    monkeypatch.setenv("FX_CACHE_TTL_SECONDS", "259200")
    today_iso = datetime.now(UTC).date().isoformat()
    aged_48h = datetime.now(UTC) - timedelta(hours=48)

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.get = AsyncMock(side_effect=RuntimeError("network down"))

    # Case 1: 48h-aged _RATE_CACHE entry
    fx_server._RATE_CACHE[("USD", "EUR")] = (Decimal("0.910000"), Decimal("0.91"), aged_48h, fx_server.FX_LIVE_SOURCE, today_iso)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _r1, _raw1, _ts1, src1, is_stale1, hit1, _w1 = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert src1 == fx_server.FX_OFFLINE_FALLBACK_SOURCE
        assert is_stale1 is True
        assert hit1 is False

    # Case 2: 48h-aged _LIVE_TABLE_CACHE entry
    fx_server.clear_fx_cache()
    fx_server._LIVE_TABLE_CACHE = (dict(fx_server.USD_BASE_RATES), {"USD", "EUR"}, aged_48h, today_iso)
    with patch("mcp_servers.fx_server.httpx.AsyncClient", return_value=mock_client):
        _r2, _raw2, _ts2, src2, is_stale2, hit2, _w2 = await fx_server._lookup_rate_with_meta("USD", "EUR")
        assert src2 == fx_server.FX_OFFLINE_FALLBACK_SOURCE
        assert is_stale2 is True
        assert hit2 is False

