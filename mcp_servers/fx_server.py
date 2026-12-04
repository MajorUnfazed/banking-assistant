"""Hardened FastMCP 4 FX Rate & Currency Conversion Server (Live ECB/Frankfurter + Cache + Synthetic Fallback)."""

import json
import os
import re
import time
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated

import httpx
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from shared.config import settings
from shared.fx_state import env_bool, get_fx_runtime_flags
from shared.security import correlation_id_var, get_logger, log_mcp_audit_event

logger = get_logger("fx_mcp")

mcp = FastMCP(
    name="fx-mcp-server",
    instructions=(
        "FX rate and currency conversion MCP server using exact Decimal arithmetic and ISO-4217 "
        "minor-unit formatting. Fetches live ECB rates via Frankfurter API with in-memory TTL "
        "caching and automatic fallback to reference synthetic rates when offline."
    ),
    mask_error_details=True,
    strict_input_validation=True,
)

FX_SYNTHETIC_SOURCE = "Horizon Sandbox FX Desk (Synthetic)"
FX_PEGGED_REFERENCE_SOURCE = "Horizon Sandbox FX Desk (USD-Pegged / Reference)"
FX_LIVE_SOURCE = "European Central Bank via Frankfurter API (Live)"
FX_LIVE_STALE_OBSERVATION_SOURCE = "Frankfurter / ECB Live Feed (Stale Observation)"
FX_LIVE_STALE_SOURCE = "European Central Bank via Frankfurter API (Cached Stale Fallback)"
FX_OFFLINE_FALLBACK_SOURCE = f"{FX_SYNTHETIC_SOURCE} (Offline Fallback)"
PEGGED_CURRENCIES: frozenset[str] = frozenset({"AED"})
MAX_FX_OBSERVATION_AGE_DAYS: int = 5  # Covers weekends + ECB public holidays
MAX_STALE_CACHE_AGE_SECONDS: int = 86_400  # 24 hours max warm-cache stale age

# Reference synthetic rates quoted as units per 1.000000 USD (also used for pegged AED / offline fallback)
USD_BASE_RATES: dict[str, Decimal] = {
    "USD": Decimal("1.000000"),
    "EUR": Decimal("0.920000"),
    "GBP": Decimal("0.790000"),
    "INR": Decimal("84.250000"),
    "JPY": Decimal("152.400000"),
    "CAD": Decimal("1.385000"),
    "AUD": Decimal("1.530000"),
    "SGD": Decimal("1.340000"),
    "CHF": Decimal("0.882000"),
    "AED": Decimal("3.672500"),
}

# ISO-4217 minor-unit decimal places per supported currency
CURRENCY_MINOR_UNITS: dict[str, int] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "INR": 2,
    "JPY": 0,
    "CAD": 2,
    "AUD": 2,
    "SGD": 2,
    "CHF": 2,
    "AED": 2,
}

_ISO_4217_RE = re.compile(r"^[A-Z]{3}$")
_STRICT_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STRICT_AMOUNT_RE = re.compile(r"^(?:(?:\d{1,3}(?:,\d{3})+)|\d+)(?:\.\d+)?$")
_RATE_QUANT = Decimal("0.000001")

# In-memory TTL cache: (base, target) -> (rate_6dp, raw_ratio, fetched_at_utc, source_label, observation_date_str)
_RATE_CACHE: dict[tuple[str, str], tuple[Decimal, Decimal, datetime, str, str]] = {}
# Cached live USD base table: (rates_dict, live_symbols_set, fetched_at_utc, observation_date_str)
_LIVE_TABLE_CACHE: tuple[dict[str, Decimal], set[str], datetime, str] | None = None


class ExchangeRateOutput(BaseModel):
    base_currency: str = Field(description="3-letter ISO-4217 base currency code.")
    target_currency: str = Field(description="3-letter ISO-4217 target currency code.")
    rate: str = Field(description="Exchange rate formatted to 6 decimal places using Decimal ROUND_HALF_UP.")
    timestamp: str = Field(description="UTC ISO-8601 timestamp when the rate was obtained.")
    source: str = Field(description="Authoritative rate provider or synthetic fallback label.")
    is_stale: bool = Field(description="True when the rate is stale or served from an expired cache fallback.")
    cache_hit: bool = Field(description="True when served from the in-memory TTL pair cache.")
    warning: str | None = Field(default=None, description="Optional staleness or fallback advisory notice.")


class CurrencyConversionOutput(BaseModel):
    original_amount: str = Field(description="Source amount formatted to source currency ISO-4217 minor units.")
    from_currency: str = Field(description="3-letter ISO-4217 source currency code.")
    to_currency: str = Field(description="3-letter ISO-4217 destination currency code.")
    rate: str = Field(description="Applied exchange rate formatted to 6 decimal places.")
    converted_amount: str = Field(description="Converted amount formatted to target currency ISO-4217 minor units.")
    timestamp: str = Field(description="UTC ISO-8601 timestamp when the rate was obtained.")
    source: str = Field(description="Authoritative rate provider or synthetic fallback label.")
    is_stale: bool = Field(description="True when calculated using a stale rate.")
    cache_hit: bool = Field(description="True when served from the in-memory TTL pair cache.")
    warning: str | None = Field(default=None, description="Optional staleness or fallback advisory notice.")


class SupportedCurrencyItem(BaseModel):
    code: str = Field(description="3-letter ISO-4217 currency code.")
    minor_units: int = Field(description="ISO-4217 decimal minor-unit precision (e.g. 2 for USD, 0 for JPY).")


class SupportedCurrenciesOutput(BaseModel):
    currencies: list[SupportedCurrencyItem] = Field(description="Supported ISO-4217 currencies and minor units.")
    count: int = Field(description="Total number of supported currencies.")
    source: str = Field(description="Active FX rate provider mode.")


def clear_fx_cache() -> None:
    """Clear in-memory pair and live-feed FX caches."""
    global _LIVE_TABLE_CACHE
    _RATE_CACHE.clear()
    _LIVE_TABLE_CACHE = None


def _get_ttl_seconds() -> int:
    raw = os.environ.get("FX_CACHE_TTL_SECONDS")
    if raw is not None:
        try:
            val = int(raw.strip())
            if val >= 0:
                return val
        except ValueError:
            logger.warning("Invalid FX_CACHE_TTL_SECONDS=%r; falling back to default %d", raw, settings.fx_cache_ttl_seconds)
    return settings.fx_cache_ttl_seconds


def _extract_trace_id(ctx: Context | None) -> str:
    meta = ctx.request_context.meta if ctx is not None and ctx.request_context is not None else None
    if isinstance(meta, dict):
        return str(meta.get("trace_id", "-"))
    return "-"


def _validate_currency(code: str, field_name: str) -> str:
    if not isinstance(code, str):
        raise ToolError(f"INVALID_CURRENCY: {field_name} must be a 3-letter ISO-4217 string.")
    normalized = code.strip().upper()
    if not _ISO_4217_RE.match(normalized):
        raise ToolError(f"INVALID_CURRENCY: '{code}' is not a valid 3-letter ISO-4217 code.")
    if normalized not in USD_BASE_RATES:
        supported = ", ".join(sorted(USD_BASE_RATES.keys()))
        raise ToolError(
            f"UNSUPPORTED_CURRENCY: '{normalized}' is not supported. Supported currencies: {supported}."
        )
    return normalized


def _quant_for_currency(code: str) -> tuple[Decimal, int]:
    decimals = CURRENCY_MINOR_UNITS.get(code, 2)
    quant = Decimal("1") if decimals == 0 else Decimal(f"0.{'0' * (decimals - 1)}1")
    return quant, decimals


def _parse_strict_obs_date(raw_date: object) -> tuple[str, date] | None:
    """Parse strict `YYYY-MM-DD` string date; return `(clean_str, parsed_date)` or None."""
    if not isinstance(raw_date, str):
        return None
    obs_clean = raw_date.strip()
    if not _STRICT_ISO_DATE_RE.fullmatch(obs_clean):
        return None
    try:
        return obs_clean, date.fromisoformat(obs_clean)
    except ValueError:
        return None


def _is_obs_date_fresh(obs_date_str: str | None, today_utc: date) -> bool:
    """Return True when `obs_date_str` is strict ISO YYYY-MM-DD, not future (> today UTC), and <= MAX_FX_OBSERVATION_AGE_DAYS old."""
    parsed = _parse_strict_obs_date(obs_date_str)
    if parsed is None:
        return False
    _, parsed_obs = parsed
    if parsed_obs > today_utc:
        return False
    return (today_utc - parsed_obs).days <= MAX_FX_OBSERVATION_AGE_DAYS


async def _fetch_live_usd_rates(
    now: datetime,
    ttl_seconds: int,
) -> tuple[dict[str, Decimal], set[str], datetime, str, bool, str | None, bool]:
    """Fetch live USD base rates from Frankfurter/ECB API with strict contract validation, caching, and fallback.

    Returns `(rates_map, live_symbols, timestamp_utc, source_label, is_stale, observation_date_str, obs_stale)`.
    """
    global _LIVE_TABLE_CACHE

    live_enabled = env_bool("FX_LIVE_API_ENABLED", settings.fx_live_api_enabled)
    if not live_enabled:
        return dict(USD_BASE_RATES), set(), now, FX_SYNTHETIC_SOURCE, False, None, False

    effective_ttl = min(max(0, int(ttl_seconds)), MAX_STALE_CACHE_AGE_SECONDS)
    if _LIVE_TABLE_CACHE is not None:
        cached_table, cached_live_syms, cached_ts, cached_obs_date = _LIVE_TABLE_CACHE
        cache_age = (now - cached_ts).total_seconds()
        if (
            effective_ttl > 0
            and cache_age <= MAX_STALE_CACHE_AGE_SECONDS
            and cache_age < effective_ttl
            and _is_obs_date_fresh(cached_obs_date, now.date())
        ):
            return cached_table, cached_live_syms, cached_ts, FX_LIVE_SOURCE, False, cached_obs_date, False

    api_url = os.environ.get("FX_API_URL", settings.fx_api_url)
    try:
        timeout = float(os.environ.get("FX_API_TIMEOUT_SECONDS", str(settings.fx_api_timeout_seconds)))
    except ValueError:
        timeout = settings.fx_api_timeout_seconds

    symbols = ",".join(c for c in sorted(USD_BASE_RATES.keys()) if c not in {"USD", "AED"})
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(api_url, params={"base": "USD", "symbols": symbols})
            resp.raise_for_status()
            raw_text = getattr(resp, "text", None)
            if isinstance(raw_text, str) and raw_text.strip():
                payload = json.loads(raw_text, parse_float=Decimal, parse_int=Decimal)
            else:
                payload = resp.json()

        if not isinstance(payload, dict):
            raise ValueError("Live FX payload must be a JSON object")

        payload_base = str(payload.get("base", "")).strip().upper()
        if payload_base != "USD":
            raise ValueError(f"Unexpected FX base currency: {payload.get('base')!r}")

        raw_obs_date = payload.get("date")
        parsed = _parse_strict_obs_date(raw_obs_date)
        if parsed is None:
            raise ValueError(f"Live FX payload missing or invalid strict YYYY-MM-DD 'date': {raw_obs_date!r}")
        observation_date, parsed_obs = parsed
        if parsed_obs > now.date():
            raise ValueError(f"Future FX observation date rejected: {observation_date}")

        obs_stale = (now.date() - parsed_obs).days > MAX_FX_OBSERVATION_AGE_DAYS
        obs_ts = datetime(parsed_obs.year, parsed_obs.month, parsed_obs.day, tzinfo=UTC) if obs_stale else now

        raw_rates = payload.get("rates")
        if not isinstance(raw_rates, dict) or not raw_rates:
            raise ValueError("Live FX payload missing 'rates' object")

        merged: dict[str, Decimal] = dict(USD_BASE_RATES)
        merged["USD"] = Decimal("1.000000")
        live_syms: set[str] = {"USD"}
        for code, val in raw_rates.items():
            code_u = str(code).strip().upper()
            if code_u in USD_BASE_RATES:
                if isinstance(val, bool):
                    raise ValueError(f"Non-numeric live FX rate for {code_u}: {val!r}")
                if isinstance(val, Decimal):
                    dec_val = val
                else:
                    try:
                        dec_val = Decimal(str(val))
                    except InvalidOperation as exc:
                        raise ValueError(f"Non-numeric live FX rate for {code_u}: {val!r}") from exc
                if not dec_val.is_finite() or dec_val <= Decimal("0"):
                    raise ValueError(f"Invalid non-positive live FX rate for {code_u}: {val!r}")
                if code_u == "USD":
                    if dec_val != Decimal("1"):
                        raise ValueError(f"Invalid USD base normalization in FX payload: {dec_val}")
                    continue
                merged[code_u] = dec_val
                live_syms.add(code_u)
        if len(live_syms) <= 1:
            raise ValueError("Live FX payload contained zero valid positive currency rates")

        if obs_stale:
            logger.warning(
                "Live FX payload observation date %r exceeds %d-day freshness window; marking STALE.",
                observation_date,
                MAX_FX_OBSERVATION_AGE_DAYS,
            )
            return merged, live_syms, obs_ts, FX_LIVE_STALE_OBSERVATION_SOURCE, True, observation_date, True

        _LIVE_TABLE_CACHE = (merged, live_syms, now, observation_date)
        return merged, live_syms, now, FX_LIVE_SOURCE, False, observation_date, False
    except Exception as exc:
        logger.warning(
            "Live FX provider unavailable (%s: %s); falling back gracefully.",
            type(exc).__name__,
            exc,
        )
        if _LIVE_TABLE_CACHE is not None:
            cached_table, cached_live_syms, cached_ts, cached_obs_date = _LIVE_TABLE_CACHE
            if (now - cached_ts).total_seconds() <= MAX_STALE_CACHE_AGE_SECONDS:
                return (
                    cached_table,
                    cached_live_syms,
                    cached_ts,
                    FX_LIVE_STALE_SOURCE,
                    True,
                    cached_obs_date,
                    False,
                )
            logger.warning("Warm FX cache exceeded %ds max stale age; discarding stale table.", MAX_STALE_CACHE_AGE_SECONDS)
            _LIVE_TABLE_CACHE = None
        # Cold-cache or expired-stale offline fallback MUST be flagged stale and NEVER cached fresh
        return dict(USD_BASE_RATES), set(), now, FX_OFFLINE_FALLBACK_SOURCE, True, None, False


async def _lookup_rate_with_meta(
    base: str,
    target: str,
) -> tuple[Decimal, Decimal, datetime, str, bool, bool, str | None]:
    """Return `(rate_6dp, raw_ratio, timestamp_utc, source, is_stale, cache_hit, custom_warning)`."""
    simulate_stale, simulate_outage = get_fx_runtime_flags()
    if simulate_outage:
        raise ToolError("FX_SERVICE_UNAVAILABLE: FX rate provider outage is currently active.")

    ttl_seconds = min(max(0, int(_get_ttl_seconds())), MAX_STALE_CACHE_AGE_SECONDS)
    now = datetime.now(UTC)

    # Short-circuit identity pair (e.g. USD/USD) without unnecessary external HTTP calls
    # Never attribute non-ECB pegged AED to live ECB
    if base == target:
        identity = Decimal("1.000000")
        live_enabled = env_bool("FX_LIVE_API_ENABLED", settings.fx_live_api_enabled)
        if base in PEGGED_CURRENCIES and live_enabled:
            source = FX_PEGGED_REFERENCE_SOURCE
        elif live_enabled:
            source = "Horizon Sandbox FX Desk (Identity 1:1)"
        else:
            source = FX_SYNTHETIC_SOURCE
        if simulate_stale:
            stale_ts = now - timedelta(seconds=max(ttl_seconds + 3600, 7200))
            return identity, identity, stale_ts, source, True, False, None
        return identity, identity, now, source, False, False, None

    live_enabled = env_bool("FX_LIVE_API_ENABLED", settings.fx_live_api_enabled)
    key = (base, target)
    cached = _RATE_CACHE.get(key)
    if cached is not None:
        cached_rate, cached_raw, cached_ts, cached_source, cached_obs_date = cached
        age = (now - cached_ts).total_seconds()
        obs_ok = (not live_enabled) or _is_obs_date_fresh(cached_obs_date, now.date())
        if age > MAX_STALE_CACHE_AGE_SECONDS:
            _RATE_CACHE.pop(key, None)
        elif ttl_seconds > 0 and age < ttl_seconds and obs_ok and not simulate_stale:
            return cached_rate, cached_raw, cached_ts, cached_source, False, True, None
        elif simulate_stale and age <= MAX_STALE_CACHE_AGE_SECONDS:
            stale_ts = cached_ts if age > ttl_seconds else now - timedelta(seconds=max(ttl_seconds + 3600, 7200))
            return cached_rate, cached_raw, stale_ts, cached_source, True, True, None
        elif not obs_ok:
            _RATE_CACHE.pop(key, None)

    rates_table, live_syms, fetched_ts, source, live_stale, obs_date_str, obs_stale = (
        await _fetch_live_usd_rates(now, ttl_seconds)
    )
    custom_warning: str | None = None
    missing_syms = {sym for sym in (base, target) if sym not in live_syms}

    # Attribute missing symbols accurately: only PEGGED_CURRENCIES use FX_PEGGED_REFERENCE_SOURCE;
    # any missing non-pegged currency (e.g. EUR/GBP/JPY omitted from partial feed) uses stale offline fallback!
    if source in {FX_LIVE_SOURCE, FX_LIVE_STALE_SOURCE, FX_LIVE_STALE_OBSERVATION_SOURCE} and missing_syms:
        if missing_syms.issubset(PEGGED_CURRENCIES):
            if source == FX_LIVE_SOURCE and not obs_stale:
                source = FX_PEGGED_REFERENCE_SOURCE
            else:
                source = f"{FX_PEGGED_REFERENCE_SOURCE} (Cached Stale Fallback)"
                live_stale = True
        else:
            missing_non_pegged = ", ".join(sorted(missing_syms - PEGGED_CURRENCIES))
            source = FX_OFFLINE_FALLBACK_SOURCE
            live_stale = True
            custom_warning = (
                f"Live FX provider omitted rate(s) for {missing_non_pegged}; "
                "serving unverified offline synthetic fallback rate. Confirm live market rates before transacting."
            )

    if obs_stale and custom_warning is None:
        custom_warning = (
            f"Live FX provider returned STALE observation date ({obs_date_str}); "
            "confirm live market rates before executing transfers."
        )

    raw_ratio = rates_table[target] / rates_table[base]
    rate = raw_ratio.quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)

    if simulate_stale:
        ts = now - timedelta(seconds=max(ttl_seconds + 3600, 7200))
        return rate, raw_ratio, ts, source, True, False, custom_warning

    if not live_stale and not obs_stale and ttl_seconds > 0:
        _RATE_CACHE[key] = (rate, raw_ratio, fetched_ts, source, obs_date_str or "")
    return rate, raw_ratio, fetched_ts, source, live_stale, False, custom_warning


async def _lookup_rate(base: str, target: str) -> tuple[Decimal, Decimal, datetime, str, bool, bool]:
    """Return `(rate_6dp, raw_ratio, timestamp_utc, source, is_stale, cache_hit)`."""
    rate, raw_ratio, ts, source, is_stale, cache_hit, _warn = await _lookup_rate_with_meta(base, target)
    return rate, raw_ratio, ts, source, is_stale, cache_hit


@mcp.tool
async def get_exchange_rate(
    ctx: Context,
    base_currency: Annotated[
        str,
        Field(description="3-letter ISO-4217 base currency code (e.g., USD, EUR, GBP, INR, JPY)."),
    ],
    target_currency: Annotated[
        str,
        Field(description="3-letter ISO-4217 target currency code (e.g., EUR, USD, JPY)."),
    ],
) -> ExchangeRateOutput:
    """Get exchange rate between two ISO-4217 currencies with source, UTC timestamp, and staleness metadata."""
    started = time.perf_counter()
    trace_id = _extract_trace_id(ctx)
    token = correlation_id_var.set(trace_id)
    try:
        base = _validate_currency(base_currency, "base_currency")
        target = _validate_currency(target_currency, "target_currency")
        rate, _raw_ratio, ts, source, is_stale, cache_hit, custom_warn = await _lookup_rate_with_meta(
            base, target
        )
        warning = (
            custom_warn
            if is_stale and custom_warn
            else (
                "Live FX provider unavailable; serving unverified offline synthetic fallback rate. "
                "Confirm live market rates before executing transfers."
                if is_stale and source == FX_OFFLINE_FALLBACK_SOURCE
                else (
                    "Exchange rate feed is currently marked STALE. Confirm live market rates before executing transfers."
                    if is_stale
                    else None
                )
            )
        )
        latency_ms = (time.perf_counter() - started) * 1000.0
        log_mcp_audit_event(
            server="fx",
            tool_name="get_exchange_rate",
            trace_id=trace_id,
            cif_number=None,
            status="stale" if is_stale else "ok",
            latency_ms=latency_ms,
            metadata={"pair": f"{base}/{target}", "cache_hit": cache_hit, "source": source},
        )
        return ExchangeRateOutput(
            base_currency=base,
            target_currency=target,
            rate=f"{rate:.6f}",
            timestamp=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            source=source,
            is_stale=is_stale,
            cache_hit=cache_hit,
            warning=warning,
        )
    except ToolError as exc:
        latency_ms = (time.perf_counter() - started) * 1000.0
        code = str(exc).split(":", 1)[0].strip()
        log_mcp_audit_event(
            server="fx",
            tool_name="get_exchange_rate",
            trace_id=trace_id,
            cif_number=None,
            status="error",
            latency_ms=latency_ms,
            error_code=code,
            metadata={"base_currency": str(base_currency), "target_currency": str(target_currency)},
        )
        raise
    finally:
        correlation_id_var.reset(token)


@mcp.tool
async def convert_currency(
    ctx: Context,
    amount: Annotated[
        str | int | float,
        Field(description="Positive monetary amount (> 0 and <= 1,000,000,000) as a decimal string or number."),
    ],
    from_currency: Annotated[
        str,
        Field(description="3-letter ISO-4217 source currency code (e.g., USD)."),
    ],
    to_currency: Annotated[
        str,
        Field(description="3-letter ISO-4217 destination currency code (e.g., EUR, JPY)."),
    ],
) -> CurrencyConversionOutput:
    """Convert a positive monetary amount between two ISO-4217 currencies using exact Decimal arithmetic."""
    started = time.perf_counter()
    trace_id = _extract_trace_id(ctx)
    token = correlation_id_var.set(trace_id)
    try:
        if isinstance(amount, bool):
            raise ToolError("INVALID_AMOUNT: boolean values are not valid monetary amounts.")
        src = _validate_currency(from_currency, "from_currency")
        dst = _validate_currency(to_currency, "to_currency")

        if isinstance(amount, str):
            stripped = amount.strip()
            if not _STRICT_AMOUNT_RE.match(stripped):
                raise ToolError(
                    f"INVALID_AMOUNT: '{amount}' must be a positive decimal number (e.g. '1000' or '1,250.50')."
                )
            raw_amount = stripped.replace(",", "")
        else:
            raw_amount = str(amount).strip()

        try:
            dec_amount = Decimal(raw_amount)
        except InvalidOperation as exc:
            raise ToolError(f"INVALID_AMOUNT: '{amount}' is not a valid decimal number.") from exc

        if not dec_amount.is_finite() or dec_amount <= Decimal("0"):
            raise ToolError("INVALID_AMOUNT: amount must be a finite value greater than 0.")
        if dec_amount > Decimal("1000000000"):
            raise ToolError("INVALID_AMOUNT: amount exceeds single conversion limit (1,000,000,000).")

        src_quant, src_dp = _quant_for_currency(src)
        dst_quant, dst_dp = _quant_for_currency(dst)
        original_q = dec_amount.quantize(src_quant, rounding=ROUND_HALF_UP)
        if dec_amount.normalize() != original_q.normalize() or original_q <= Decimal("0"):
            raise ToolError(
                f"INVALID_AMOUNT: amount '{amount}' exceeds allowed minor-unit precision "
                f"({src_dp} decimal places, min {src_quant}) for {src}."
            )

        rate, raw_ratio, ts, source, is_stale, cache_hit, custom_warn = await _lookup_rate_with_meta(src, dst)
        # Multiply by full-precision Decimal ratio before rounding to avoid 6dp intermediate drift on JPY->USD
        converted_q = (original_q * raw_ratio).quantize(dst_quant, rounding=ROUND_HALF_UP)
        warning = (
            custom_warn
            if is_stale and custom_warn
            else (
                "Live FX provider unavailable; conversion used an unverified offline synthetic fallback rate."
                if is_stale and source == FX_OFFLINE_FALLBACK_SOURCE
                else (
                    "Conversion calculated using a STALE exchange rate. Confirm live rates before transacting."
                    if is_stale
                    else None
                )
            )
        )

        latency_ms = (time.perf_counter() - started) * 1000.0
        log_mcp_audit_event(
            server="fx",
            tool_name="convert_currency",
            trace_id=trace_id,
            cif_number=None,
            status="stale" if is_stale else "ok",
            latency_ms=latency_ms,
            metadata={"pair": f"{src}/{dst}", "cache_hit": cache_hit, "source": source},
        )
        return CurrencyConversionOutput(
            original_amount=f"{original_q:.{src_dp}f}",
            from_currency=src,
            to_currency=dst,
            rate=f"{rate:.6f}",
            converted_amount=f"{converted_q:.{dst_dp}f}",
            timestamp=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            source=source,
            is_stale=is_stale,
            cache_hit=cache_hit,
            warning=warning,
        )
    except ToolError as exc:
        latency_ms = (time.perf_counter() - started) * 1000.0
        code = str(exc).split(":", 1)[0].strip()
        log_mcp_audit_event(
            server="fx",
            tool_name="convert_currency",
            trace_id=trace_id,
            cif_number=None,
            status="error",
            latency_ms=latency_ms,
            error_code=code,
            metadata={"from_currency": str(from_currency), "to_currency": str(to_currency)},
        )
        raise
    finally:
        correlation_id_var.reset(token)


@mcp.tool
def list_supported_currencies(ctx: Context) -> SupportedCurrenciesOutput:
    """List all supported ISO-4217 currency codes and their decimal minor-unit precision."""
    started = time.perf_counter()
    trace_id = _extract_trace_id(ctx)
    token = correlation_id_var.set(trace_id)
    try:
        items = [
            SupportedCurrencyItem(code=code, minor_units=CURRENCY_MINOR_UNITS.get(code, 2))
            for code in sorted(USD_BASE_RATES.keys())
        ]
        live_enabled = env_bool("FX_LIVE_API_ENABLED", settings.fx_live_api_enabled)
        source = FX_LIVE_SOURCE if live_enabled else FX_SYNTHETIC_SOURCE
        log_mcp_audit_event(
            server="fx",
            tool_name="list_supported_currencies",
            trace_id=trace_id,
            cif_number=None,
            status="ok",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            metadata={"count": len(items)},
        )
        return SupportedCurrenciesOutput(currencies=items, count=len(items), source=source)
    finally:
        correlation_id_var.reset(token)


if __name__ == "__main__":
    mcp.run(transport="stdio", show_banner=False)
