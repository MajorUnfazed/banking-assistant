"""Temporal intent extraction and effective-date lifecycle evaluation for Horizon Sandbox Bank RAG."""

import calendar
import re
from datetime import date, timedelta
from typing import Any

from shared.config import settings
from shared.security import CANONICAL_DOC_VERSION_PATTERN

ALLOWED_VALIDITY_STATUSES: frozenset[str] = frozenset(
    {"ACTIVE", "EXPIRED", "SUPERSEDED", "UPCOMING", "CONFLICTING"}
)

_VERSION_DIFF_RE = re.compile(
    rf"(?i)\b("
    rf"what\s+changed|how\s+(?:did|do)\s+.+\s+change|changes?\s+between|difference\s+between|differ(?:s|ence)?\s+(?:from|between)"
    rf"|from\s+v{CANONICAL_DOC_VERSION_PATTERN}\s+to\s+v{CANONICAL_DOC_VERSION_PATTERN}"
    rf"|v{CANONICAL_DOC_VERSION_PATTERN}\s+(?:vs\.?|versus|to|and)\s+v{CANONICAL_DOC_VERSION_PATTERN}"
    r"|previous\s+version|old\s+version|old\s+vs\.?\s+new|legacy\s+version|version\s+history"
    r"|fee\s+change(?:\s+from)?|superseded\s+fee"
    r"|changed\s+from\s+20\d{2}(?:-\d{2}-\d{2})?\s+to\s+20\d{2}(?:-\d{2}-\d{2})?"
    r"|between\s+20\d{2}(?:-\d{2}-\d{2})?\s+and\s+20\d{2}(?:-\d{2}-\d{2})?"
    r"|(?:in|for)\s+20\d{2}(?:-\d{2}-\d{2})?\s+and\s+(?:in\s+|for\s+)?20\d{2}(?:-\d{2}-\d{2})?"
    r"|compare\b.+\b20\d{2}(?:-\d{2}-\d{2})?\b.+\b(?:and|vs\.?|versus|to|with)\b.+\b20\d{2}(?:-\d{2}-\d{2})?"
    r"|20\d{2}(?:-\d{2}-\d{2})?\s+(?:vs\.?|versus|to)\s+20\d{2}(?:-\d{2}-\d{2})?"
    r")\b"
)
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_BEFORE_MONTH_DAY_YEAR_RE = re.compile(
    r"(?i)\b(?:before|prior\s+to)\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+|\s+)(20\d{2})\b"
)
_BEFORE_DAY_MONTH_YEAR_RE = re.compile(
    r"(?i)\b(?:before|prior\s+to)\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(20\d{2})\b"
)
_MONTH_DAY_YEAR_RE = re.compile(
    r"(?i)\b(?:as\s+of\s+|on\s+|effective\s+|starting\s+|from\s+)?"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+|\s+)(20\d{2})\b"
)
_DAY_MONTH_YEAR_RE = re.compile(
    r"(?i)\b(?:as\s+of\s+|on\s+|effective\s+|starting\s+|from\s+)?"
    r"(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sep|sept|october|oct|november|nov|december|dec)\s+"
    r"(20\d{2})\b"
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
_AFTER_YEAR_RE = re.compile(r"(?i)\bafter\s+(20\d{2})\b")
_USER_EVENT_YEAR_RE = re.compile(
    r"(?i)\b(?:manufactured|made|built|born|opened(?:\s+\w+){0,3}|bought|purchased|acquired|issued)\s+"
    r"(?:in|on|during)\s+(20\d{2})\b"
)
_YEAR_RE = re.compile(
    r"(?i)\b(?:in|as\s+of|for|during|starting|from|effective|upcoming|scheduled)\s+(20\d{2})\b|"
    r"\b(20\d{2})\s+(?:[a-z-]+\s+){0,8}(?:annual\s+fees?|wire\s+fees?|wire\s+transfer\s+fees?|"
    r"wire\s+cut-?off(?:\s+time)?|card\s+fees?|fee\s+schedule|fees?|policy|schedule|rates?|limits?|terms)\b"
)
_UPCOMING_INTENT_RE = re.compile(
    r"(?i)\b(?:upcoming|scheduled|next)\s+(?:[a-z]+\s+){0,4}(?:fee|rate|policy|schedule|transfer)\s+"
    r"(?:change|changes|update|updates|adjustment|adjustments)\b"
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


def _collect_normalized_date_endpoints(cleaned_query: str) -> list[tuple[date, int, int]]:
    """Collect normalized calendar endpoints across mixed-precision ISO/MDY/DMY, Month-Year, and Year tokens."""
    endpoints: list[tuple[date, int, int]] = []
    occupied_spans: list[tuple[int, int]] = []

    def _overlaps(span: tuple[int, int]) -> bool:
        return any(not (span[1] <= s or span[0] >= e) for s, e in occupied_spans)

    for m in _ISO_DATE_RE.finditer(cleaned_query):
        parsed_d = parse_iso_date(m.group(0))
        if parsed_d is not None:
            endpoints.append((parsed_d, m.start(), m.end()))
            occupied_spans.append(m.span())
    for m in _MONTH_DAY_YEAR_RE.finditer(cleaned_query):
        month = _MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3))
        if 1 <= day <= calendar.monthrange(year, month)[1] and not _overlaps(m.span()):
            endpoints.append((date(year, month, day), m.start(), m.end()))
            occupied_spans.append(m.span())
    for m in _DAY_MONTH_YEAR_RE.finditer(cleaned_query):
        day = int(m.group(1))
        month = _MONTH_MAP[m.group(2).lower()]
        year = int(m.group(3))
        if 1 <= day <= calendar.monthrange(year, month)[1] and not _overlaps(m.span()):
            endpoints.append((date(year, month, day), m.start(), m.end()))
            occupied_spans.append(m.span())
    for m in _MONTH_YEAR_RE.finditer(cleaned_query):
        if _overlaps(m.span()):
            continue
        month = _MONTH_MAP[m.group(1).lower()]
        year = int(m.group(2))
        endpoints.append((date(year, month, calendar.monthrange(year, month)[1]), m.start(), m.end()))
        occupied_spans.append(m.span())
    for m in re.finditer(r"\b(20\d{2})\b", cleaned_query):
        if _overlaps(m.span(1)):
            continue
        endpoints.append((date(int(m.group(1)), 12, 31), m.start(1), m.end(1)))
        occupied_spans.append(m.span(1))
    return endpoints


def extract_temporal_intent(
    query: str,
    *,
    today: date | None = None,
) -> tuple[date | None, bool]:
    """Extract an explicit historical/future `as_of_date` and version-diff intent from `query`."""
    current = today or settings.get_reference_date()
    is_version_diff = bool(_VERSION_DIFF_RE.search(query))

    if is_version_diff:
        cleaned_diff = _USER_EVENT_YEAR_RE.sub("", query)
        diff_endpoints = _collect_normalized_date_endpoints(cleaned_diff)
        if len({d for d, _, _ in diff_endpoints}) >= 2:
            return None, True

    # 1. Explicit ISO date(s) (e.g. 2026-06-01, "before 2026-07-15", or multi-date diffs)
    iso_matches: list[tuple[re.Match[str], date]] = []
    for m in _ISO_DATE_RE.finditer(query):
        parsed_d = parse_iso_date(m.group(0))
        if parsed_d is not None:
            iso_matches.append((m, parsed_d))
    if iso_matches:
        if is_version_diff and len({d for _, d in iso_matches}) >= 2:
            return None, True
        iso_match, parsed = iso_matches[0]
        prefix = query[: iso_match.start()].lower().rstrip()
        if prefix.endswith(("before", "prior to")):
            parsed = parsed - timedelta(days=1)
        return parsed, is_version_diff

    # 2. "before July 15, 2026" / "before 15 July 2026"
    bmdy = _BEFORE_MONTH_DAY_YEAR_RE.search(query)
    if bmdy:
        month = _MONTH_MAP[bmdy.group(1).lower()]
        day = int(bmdy.group(2))
        year = int(bmdy.group(3))
        max_day = calendar.monthrange(year, month)[1]
        if 1 <= day <= max_day:
            return date(year, month, day) - timedelta(days=1), is_version_diff

    bdmy = _BEFORE_DAY_MONTH_YEAR_RE.search(query)
    if bdmy:
        day = int(bdmy.group(1))
        month = _MONTH_MAP[bdmy.group(2).lower()]
        year = int(bdmy.group(3))
        max_day = calendar.monthrange(year, month)[1]
        if 1 <= day <= max_day:
            return date(year, month, day) - timedelta(days=1), is_version_diff

    # 3. "July 15, 2026" / "10 July 2026" / "effective January 1, 2027" (multi-date aware for diffs)
    full_dates: list[tuple[int, date]] = []
    for m in _MONTH_DAY_YEAR_RE.finditer(query):
        month = _MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3))
        if 1 <= day <= calendar.monthrange(year, month)[1]:
            full_dates.append((m.start(), date(year, month, day)))
    for m in _DAY_MONTH_YEAR_RE.finditer(query):
        day = int(m.group(1))
        month = _MONTH_MAP[m.group(2).lower()]
        year = int(m.group(3))
        if 1 <= day <= calendar.monthrange(year, month)[1]:
            full_dates.append((m.start(), date(year, month, day)))
    if full_dates:
        if is_version_diff and len({d for _, d in full_dates}) >= 2:
            return None, True
        full_dates.sort(key=lambda pair: pair[0])
        return full_dates[0][1], is_version_diff

    # 4. "before July 2026" -> last day of previous month
    bmy = _BEFORE_MONTH_YEAR_RE.search(query)
    if bmy:
        month = _MONTH_MAP[bmy.group(1).lower()]
        year = int(bmy.group(2))
        return date(year, month, 1) - timedelta(days=1), is_version_diff

    # 5. "February 2024" / "as of June 2026" (leap-year aware, multi-month aware for diffs)
    my_matches: list[tuple[int, int, date]] = []
    for m in _MONTH_YEAR_RE.finditer(query):
        month = _MONTH_MAP[m.group(1).lower()]
        year = int(m.group(2))
        day = calendar.monthrange(year, month)[1]
        my_matches.append((year, month, date(year, month, day)))
    if my_matches:
        if is_version_diff and len({(y, mo) for y, mo, _ in my_matches}) >= 2:
            return None, True
        year, month, parsed_my = my_matches[0]
        if year == current.year and month == current.month:
            return None, is_version_diff
        return parsed_my, is_version_diff

    # Strip user-history event years ("manufactured in 2020", "opened in 2023") before year-level policy checks
    cleaned_for_years = _USER_EVENT_YEAR_RE.sub("", query)

    # 6. "before 2026" / "after 2026"
    before_yr = _BEFORE_YEAR_RE.search(cleaned_for_years)
    if before_yr:
        year = int(before_yr.group(1))
        return date(year - 1, 12, 31), is_version_diff

    all_years = sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", cleaned_for_years)})
    if is_version_diff and len(all_years) >= 2:
        return None, is_version_diff

    after_yr = _AFTER_YEAR_RE.search(cleaned_for_years)
    if after_yr:
        year = int(after_yr.group(1))
        return date(year + 1, 1, 1), is_version_diff

    # 7. Year-level temporal references ("in 2025", "2024 Premier card fee", "2027 wire fee")
    year_match = _YEAR_RE.search(cleaned_for_years)
    if year_match:
        year_str = year_match.group(1) or year_match.group(2)
        if year_str:
            year = int(year_str)
            if year != current.year:
                return date(year, 12, 31), is_version_diff

    if (
        not all_years
        and not re.search(r"(?i)\b(?:current|currently|today|now|already)\b", query)
        and _UPCOMING_INTENT_RE.search(query)
    ):
        return date(current.year + 1, 12, 31), is_version_diff

    return None, is_version_diff


def extract_version_diff_upper_date(query: str, *, today: date | None = None) -> date | None:
    """Return the inclusive upper date bound for a version-comparison query, or None if unbounded."""
    current = today or settings.get_reference_date()
    cleaned = _USER_EVENT_YEAR_RE.sub("", query)

    # Normalize ALL mixed-precision dates (ISO/MDY/DMY, Month-Year, standalone Year) before selecting max()
    endpoints = _collect_normalized_date_endpoints(cleaned)
    if endpoints:
        return max(d for d, _, _ in endpoints)

    # Explicit version tokens (v1.0, v2.0, v2.1.0) or upcoming/future keywords -> unbounded
    if re.search(rf"(?i)\bv{CANONICAL_DOC_VERSION_PATTERN}\b", query) or re.search(
        r"(?i)\b(?:upcoming|scheduled|next\s+year|future)\b", query
    ):
        return None

    # Unscoped historical comparison ("How did wire fees change?") -> cap at today
    return current


def is_chunk_effective_on(
    meta: dict[str, Any],
    *,
    ref_date: date,
    today: date,
    include_inactive: bool,
    is_historical_or_future: bool,
    has_point_in_time_bound: bool,
    max_version_diff_year: int | None = None,
    max_version_diff_date: date | None = None,
) -> bool:
    """Evaluate whether a chunk's temporal lifecycle window covers `ref_date` cleanly."""
    status = str(meta.get("validity_status", "ACTIVE")).strip().upper()
    if status not in ALLOWED_VALIDITY_STATUSES or status == "CONFLICTING":
        return False

    raw_eff = str(meta.get("effective_date", "") or "").strip()
    eff = parse_iso_date(raw_eff)
    if raw_eff and eff is None:
        return False
    raw_exp = str(meta.get("expiry_date", "") or "").strip()
    exp = parse_iso_date(raw_exp)
    if raw_exp and exp is None:
        return False

    if include_inactive:
        upper = max_version_diff_date or (
            date(max_version_diff_year, 12, 31) if max_version_diff_year is not None else None
        )
        if has_point_in_time_bound:
            # Enforce [effective_date, expiry_date] window for BOTH explicit as_of_date AND inferred historical dates
            if eff is not None and eff > ref_date:
                return False
            if exp is not None and ref_date > exp:
                return False
            if status == "UPCOMING" and (eff is None or eff > ref_date):
                return False
        elif upper is not None:
            # Enforce upper effective_date bound across ALL lifecycle statuses for date-bounded version diffs
            if eff is not None and eff > upper:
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

    Keeps earlier disjoint topic amendments active concurrently: an earlier rolled amendment A
    is superseded ONLY when a later amendment B (eff_B > eff_A) is a full-document replacement
    (empty amends_topics) OR all of A's amended topics are covered by later amendments.
    """
    upcoming_by_prod: dict[str, list[tuple[date, str, set[str]]]] = {}
    for cid in eligible_ids:
        meta = metas[cid]
        if str(meta.get("validity_status", "")).upper() != "UPCOMING":
            continue
        eff = parse_iso_date(str(meta.get("effective_date", "")))
        if eff is not None and eff <= ref_date:
            prod = str(meta.get("product_name", ""))
            topics = {
                t.strip().lower()
                for t in str(meta.get("amends_topics", "") or "").split(",")
                if t.strip()
            }
            upcoming_by_prod.setdefault(prod, []).append((eff, cid, topics))

    if not upcoming_by_prod:
        return eligible_ids, {}

    latest_by_prod: dict[str, set[str]] = {}
    stale_upcoming: set[str] = set()
    for prod, entries in upcoming_by_prod.items():
        surviving: set[str] = set()
        for eff_a, cid_a, topics_a in entries:
            later_entries = [(eff_b, topics_b) for eff_b, _, topics_b in entries if eff_b > eff_a]
            if not later_entries:
                surviving.add(cid_a)
                continue
            has_later_full_replacement = any(not topics_b for _, topics_b in later_entries)
            if has_later_full_replacement:
                stale_upcoming.add(cid_a)
                continue
            if topics_a:
                covered_by_later = set().union(*(topics_b for _, topics_b in later_entries))
                if topics_a.issubset(covered_by_later):
                    stale_upcoming.add(cid_a)
                    continue
            surviving.add(cid_a)
        if surviving:
            latest_by_prod[prod] = surviving

    return eligible_ids - stale_upcoming, latest_by_prod
