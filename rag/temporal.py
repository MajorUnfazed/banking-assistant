"""Temporal intent extraction and effective-date lifecycle evaluation for Horizon Sandbox Bank RAG."""

import calendar
import re
from datetime import date, timedelta
from typing import Any

from shared.config import settings

_VERSION_DIFF_RE = re.compile(
    r"(?i)\b("
    r"what\s+changed|how\s+(?:did|do)\s+.+\s+change|changes?\s+between|difference\s+between|differ(?:s|ence)?\s+from"
    r"|from\s+v\d+(?:\.\d+)?\s+to\s+v\d+(?:\.\d+)?|v\d+(?:\.\d+)?\s+(?:vs\.?|versus|to|and)\s+v\d+(?:\.\d+)?"
    r"|previous\s+version|old\s+version|old\s+vs\.?\s+new|legacy\s+version|version\s+history"
    r"|fee\s+change(?:\s+from)?|superseded\s+fee"
    r"|changed\s+from\s+20\d{2}\s+to\s+20\d{2}|between\s+20\d{2}\s+and\s+20\d{2}"
    r"|20\d{2}\s+(?:vs\.?|versus|to)\s+20\d{2}"
    r")\b"
)
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_BEFORE_MONTH_DAY_YEAR_RE = re.compile(
    r"(?i)\b(?:before|prior\s+to)\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+|\s+)(20\d{2})\b"
)
_MONTH_DAY_YEAR_RE = re.compile(
    r"(?i)\b(?:as\s+of\s+|on\s+|effective\s+|starting\s+|from\s+)?"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+|\s+)(20\d{2})\b"
)
_BEFORE_MONTH_YEAR_RE = re.compile(
    r"(?i)\b(?:before|prior\s+to)\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+(20\d{2})\b"
)
_MONTH_YEAR_RE = re.compile(
    r"(?i)\b(?:as\s+of\s+|in\s+|for\s+|effective\s+|starting\s+|from\s+)?"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+(20\d{2})\b"
)
_BEFORE_YEAR_RE = re.compile(r"(?i)\b(?:before|prior\s+to)\s+(20\d{2})\b")
_YEAR_RE = re.compile(
    r"(?i)\b(?:in|as\s+of|for|during|starting|from|effective|upcoming|scheduled)\s+(20\d{2})\b|"
    r"\b(20\d{2})\s+(?:[a-z]+\s+){0,3}(?:annual\s+fees?|wire\s+fees?|wire\s+transfer\s+fees?|fee\s+schedule|policy|schedule|rates?|limits?|terms)\b"
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def parse_iso_date(raw: str | None) -> date | None:
    """Parse an exact ISO YYYY-MM-DD calendar date safely, returning None on malformed input."""
    if not raw or not str(raw).strip():
        return None
    cleaned = str(raw).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def extract_temporal_intent(
    query: str,
    *,
    today: date | None = None,
) -> tuple[date | None, bool]:
    """Extract an explicit historical/future `as_of_date` and version-diff intent from `query`."""
    current = today or settings.get_reference_date()
    is_version_diff = bool(_VERSION_DIFF_RE.search(query))

    # 1. Explicit ISO date (e.g. 2026-06-01 or "before 2026-07-15")
    iso_match = _ISO_DATE_RE.search(query)
    if iso_match:
        parsed = parse_iso_date(iso_match.group(0))
        if parsed is not None:
            prefix = query[: iso_match.start()].lower().rstrip()
            if prefix.endswith(("before", "prior to")):
                parsed = parsed - timedelta(days=1)
            return parsed, is_version_diff

    # 2. "before July 15, 2026" / "prior to July 15 2026"
    bmdy = _BEFORE_MONTH_DAY_YEAR_RE.search(query)
    if bmdy:
        month = _MONTH_MAP[bmdy.group(1).lower()]
        day = int(bmdy.group(2))
        year = int(bmdy.group(3))
        max_day = calendar.monthrange(year, month)[1]
        if 1 <= day <= max_day:
            return date(year, month, day) - timedelta(days=1), is_version_diff

    # 3. "July 15, 2026" / "effective January 1, 2027"
    mdy = _MONTH_DAY_YEAR_RE.search(query)
    if mdy:
        month = _MONTH_MAP[mdy.group(1).lower()]
        day = int(mdy.group(2))
        year = int(mdy.group(3))
        max_day = calendar.monthrange(year, month)[1]
        if 1 <= day <= max_day:
            return date(year, month, day), is_version_diff

    # 4. "before July 2026" -> last day of previous month
    bmy = _BEFORE_MONTH_YEAR_RE.search(query)
    if bmy:
        month = _MONTH_MAP[bmy.group(1).lower()]
        year = int(bmy.group(2))
        return date(year, month, 1) - timedelta(days=1), is_version_diff

    # 5. "February 2024" / "as of June 2026" (leap-year aware via calendar.monthrange)
    my_match = _MONTH_YEAR_RE.search(query)
    if my_match:
        month = _MONTH_MAP[my_match.group(1).lower()]
        year = int(my_match.group(2))
        day = calendar.monthrange(year, month)[1]
        if year == current.year and month == current.month:
            return None, is_version_diff
        return date(year, month, day), is_version_diff

    # 6. "before 2026" / "prior to 2026" -> Dec 31 of previous year
    before_yr = _BEFORE_YEAR_RE.search(query)
    if before_yr:
        year = int(before_yr.group(1))
        return date(year - 1, 12, 31), is_version_diff

    # 7. Year-level temporal references ("in 2025", "2027 wire fee")
    #    Skip single-year point-in-time narrowing when the query explicitly compares two years (e.g. "2024 to 2026")
    all_years = sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", query)})
    if is_version_diff and len(all_years) >= 2:
        return None, is_version_diff

    year_match = _YEAR_RE.search(query)
    if year_match:
        year_str = year_match.group(1) or year_match.group(2)
        if year_str:
            year = int(year_str)
            if year != current.year:
                return date(year, 12, 31), is_version_diff

    return None, is_version_diff


def is_chunk_effective_on(
    meta: dict[str, Any],
    *,
    ref_date: date,
    today: date,
    include_inactive: bool,
    is_historical_or_future: bool,
    has_point_in_time_bound: bool,
    max_version_diff_year: int | None = None,
) -> bool:
    """Evaluate whether a chunk's temporal lifecycle window covers `ref_date` cleanly."""
    status = str(meta.get("validity_status", "ACTIVE")).upper()
    if status == "CONFLICTING":
        return False

    eff = parse_iso_date(str(meta.get("effective_date", "")))
    exp = parse_iso_date(str(meta.get("expiry_date", "")))

    if include_inactive:
        if has_point_in_time_bound:
            # Enforce effective_date <= ref_date for BOTH explicit as_of_date AND inferred historical dates ("in 2024")
            if eff is not None and eff > ref_date:
                return False
            if status == "UPCOMING" and (eff is None or eff > ref_date):
                return False
        elif max_version_diff_year is not None:
            # Version-diff queries (e.g. "2024 to 2026") must not leak future UPCOMING schedules beyond requested years
            if status == "UPCOMING" and eff is not None and eff.year > max_version_diff_year:
                return False
        return True

    if not is_historical_or_future:
        # Roll forward UPCOMING policies automatically once their effective_date <= today
        if status not in {"ACTIVE", "UPCOMING"}:
            return False
        if eff is not None and eff > today:
            return False
        if exp is not None and exp < today:
            return False
        return True

    # Point-in-time query in the past (ref_date < today):
    # Allow any non-CONFLICTING doc (including rolled-forward UPCOMING!) whose [effective_date, expiry_date] covers ref_date
    if ref_date < today:
        if status == "UPCOMING" and (eff is None or eff > ref_date):
            return False
        if eff is not None and eff > ref_date:
            return False
        if exp is not None and ref_date > exp:
            return False
        return True

    # Future point-in-time query (ref_date > today): allow UPCOMING or ACTIVE docs effective on ref_date
    if status in {"EXPIRED", "SUPERSEDED"}:
        return False
    if eff is not None and eff > ref_date:
        return False
    if exp is not None and ref_date > exp:
        return False
    return True


def select_latest_rolled_upcoming_ids(
    eligible_ids: set[str],
    metas: dict[str, dict[str, Any]],
    *,
    ref_date: date,
) -> tuple[set[str], dict[str, set[str]]]:
    """Tie-break multiple UPCOMING schedules per product by latest effective_date <= ref_date.

    Returns `(filtered_eligible_ids, product_name -> latest_upcoming_chunk_ids)`.
    Older ACTIVE chunks are NOT blindly stripped here so partial-amendment roll-forward can
    fall back to un-amended sections when the upcoming amendment does not cover a queried section.
    """
    upcoming_by_prod: dict[str, list[tuple[date, str]]] = {}
    for cid in eligible_ids:
        meta = metas[cid]
        if str(meta.get("validity_status", "")).upper() != "UPCOMING":
            continue
        eff = parse_iso_date(str(meta.get("effective_date", "")))
        if eff is not None and eff <= ref_date:
            prod = str(meta.get("product_name", ""))
            upcoming_by_prod.setdefault(prod, []).append((eff, cid))

    if not upcoming_by_prod:
        return eligible_ids, {}

    latest_by_prod: dict[str, set[str]] = {}
    stale_upcoming: set[str] = set()
    for prod, entries in upcoming_by_prod.items():
        max_eff = max(eff for eff, _ in entries)
        latest_cids = {cid for eff, cid in entries if eff == max_eff}
        latest_by_prod[prod] = latest_cids
        for eff, cid in entries:
            if eff < max_eff:
                stale_upcoming.add(cid)

    return eligible_ids - stale_upcoming, latest_by_prod
