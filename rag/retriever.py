"""True Hybrid (Dense Chroma HNSW + BM25Okapi + RRF + CrossEncoder Reranker) & Temporally Version-Aware RAG Retriever."""

import calendar
import hashlib
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import chromadb
import numpy as np

from rag.bm25 import BANKING_SYNONYMS, STOPWORDS, BM25Index, stem_token, tokenize_text
from rag.ingest import (
    _MANIFEST_FILENAME,
    LocalSentenceTransformerEmbeddingFunction,
    get_sentence_transformer,
)
from shared.config import settings
from shared.fx_state import env_bool
from shared.security import get_logger

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder

logger = get_logger("rag_retriever")

_RERANKER_CACHE: dict[str, Any] = {}
_RERANKER_LOCK = threading.Lock()


def get_cross_encoder(model_name: str | None = None) -> "CrossEncoder | None":
    """Thread-safe cached loader for the local CrossEncoder neural reranker."""
    if not env_bool("RAG_RERANKER_ENABLED", settings.rag_reranker_enabled):
        return None
    target = model_name or settings.reranker_model
    with _RERANKER_LOCK:
        if target not in _RERANKER_CACHE:
            from sentence_transformers import CrossEncoder

            logger.info("Loading local CrossEncoder reranker model: %s", target)
            try:
                _RERANKER_CACHE[target] = CrossEncoder(target, local_files_only=True)
            except Exception:
                _RERANKER_CACHE[target] = CrossEncoder(target)
        return _RERANKER_CACHE[target]


_COMPARISON_RE = re.compile(
    r"(?i)\b(compare|comparison|versus|vs\.?|difference\s+between|side[-\s]by[-\s]side|better\s+between)\b"
)
_VERSION_DIFF_RE = re.compile(
    r"(?i)\b(v\d+(?:\.\d+)?\s+(?:to|vs\.?|versus|and)\s+v\d+(?:\.\d+)?|"
    r"how\s+did\s+.+\s+change|previous\s+version|old\s+vs\.?\s+new|fee\s+change\s+from|superseded\s+fee)\b"
)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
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
_YEAR_RE = re.compile(
    r"(?i)\b(?:in|as\s+of|for|during|starting|from|effective|upcoming|scheduled)\s+(20\d{2})\b|"
    r"\b(20\d{2})\s+(?:annual\s+fee|wire\s+fee|fee\s+schedule|policy|schedule|rates?|limits?|terms)\b"
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Lightweight domain query expansion for dense vector + CrossEncoder recall
_DENSE_QUERY_EXPANSIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bcds?\b"), "fixed deposit certificate of deposit term deposit"),
    (re.compile(r"(?i)\bbreak\b.*\b(cd|deposit|fd)\b"), "early withdrawal premature withdrawal penalty"),
    (re.compile(r"(?i)\b([6-9]\d)\s*[- ]?year[- ]?old\b"), "senior citizen"),
    (re.compile(r"(?i)\b(unused|inactive|not\s+touched|haven'?t\s+used)\b.*\baccount\b"), "dormant account dormancy inactivity"),
    (re.compile(r"(?i)\bdispute\b.*\bcharge\b"), "dispute chargeback unauthorized transaction"),
    (re.compile(r"(?i)\b(women|female)\b.*\b(loan|education|discount|concession)\b"), "female student concession education loan"),
    (re.compile(r"(?i)\b(travel(?:l?ing)?|abroad|overseas)\b.*\b(card|notify|notice|use)\b"), "travel notice card abroad foreign transaction"),
)

# Static aliases complement dynamic corpus product_name matching for side-by-side comparison queries
_PRODUCT_ALIASES: dict[str, tuple[str, ...]] = {
    "Horizon Everyday Savings Account": ("savings account", "everyday savings", "savings apy"),
    "Horizon Everyday Current Account": ("current account", "checking account", "everyday current"),
    "Horizon Fixed Deposit Account": ("fixed deposit", "term cd", "certificate of deposit", "fd account"),
    "Horizon Senior Citizen Special FD Scheme": ("senior citizen", "senior fd", "senior care", "wecare"),
    "Horizon NRI Banking Accounts (NRE, NRO, FCNR)": ("nri", "nre", "nro", "fcnr", "non-resident", "repatriable"),
    "Horizon Personal Loan": ("personal loan", "unsecured loan"),
    "Horizon Auto Loan": ("auto loan", "car loan", "vehicle loan", "vehicle financing"),
    "Horizon Home Mortgage Loan": ("home loan", "mortgage loan", "home mortgage", "mortgage"),
    "Horizon Scholar Education Loan & Gold Loan": ("education loan", "scholar loan", "gold loan", "hallmarked gold"),
    "Horizon Standard Debit Card": ("standard debit",),
    "Horizon Debit Card Tiers (Classic, Gold, Platinum)": (
        "classic debit",
        "gold debit",
        "gold international debit",
        "platinum debit",
        "platinum international debit",
        "debit card tier",
    ),
    "Horizon Gold Rewards Credit Card": ("gold rewards", "gold credit card"),
    "Horizon Premier Rewards Credit Card": ("premier rewards", "premier credit card", "rewards credit card", "premier card"),
    "Horizon Everyday Cashback Credit Card": ("cashback card", "cashback credit card", "everyday cashback"),
    "Customer Segments & Relationship Tiers Handbook": (
        "customer segment",
        "salary package",
        "corporate salary",
        "wealth banking",
        "relationship tier",
    ),
    "Retail Banking FAQ Brochure": ("dormant", "dormancy", "kyc verification", "lost card"),
    "Wire Transfer Policy": ("wire transfer policy", "wire transfer fee", "wire policy"),
    "Dispute and Chargeback Policy": ("dispute policy", "chargeback policy", "dispute and chargeback"),
    "ATM and Branch Operations Policy": ("atm policy", "branch hours", "branch operations"),
    "Deposit Insurance Policy": ("deposit insurance", "fdic"),
}

_MONETARY_OR_RATE_RE = re.compile(r"\$\d[\d,]*(?:\.\d{2})?|\b\d+(?:\.\d+)?%")
_WORD_RE = re.compile(r"[A-Za-z0-9]+")

# Universal banking product head nouns & conversational glue words for corpus-driven OOC grounding
_BANKING_HEAD_NOUNS: frozenset[str] = frozenset(
    {
        "account", "accounts", "card", "cards", "loan", "loans", "deposit", "deposits",
        "insurance", "mortgage", "mortgages", "check", "checks", "cheque", "cheques",
        "checking", "savings", "transfer", "transfers", "wire", "wires", "credit", "debit",
        "trading", "brokerage", "investment", "investments", "fund", "funds", "order",
        "orders", "equity", "wallet", "banking", "financing", "refinancing", "overdraft",
        "overdrafts", "custody", "plan", "plans", "lease", "leasing",
    }
)
_ATTRIBUTE_HEAD_NOUNS: frozenset[str] = frozenset(
    {"fee", "fees", "rate", "rates", "limit", "limits", "penalty", "penalties", "charge", "charges"}
)
_GENERIC_MODIFIERS: frozenset[str] = STOPWORDS | frozenset(
    {
        "all", "any", "some", "each", "every", "other", "another", "no", "new", "old",
        "active", "previous", "past", "future", "upcoming", "latest", "scheduled",
        "standard", "basic", "regular", "normal", "general", "everyday", "bank",
        "monthly", "daily", "annual", "yearly", "total", "minimum", "maximum", "min",
        "max", "average", "high", "low", "lower", "higher", "best", "good", "better",
        "free", "zero", "extra", "additional", "special", "international", "domestic",
        "foreign", "overseas", "outgoing", "incoming", "local", "online", "digital",
        "mobile", "paper", "physical", "electronic", "early", "late", "premature",
        "lost", "stolen", "frozen", "dormant", "inactive", "unused", "closed", "open",
        "opening", "closing", "get", "getting", "have", "having", "use", "using",
        "make", "making", "send", "sending", "receive", "receiving", "pay", "paying",
        "break", "breaking", "compare", "comparing", "versus", "vs", "between",
        "eligible", "qualify", "apply", "first", "second", "third", "single", "joint",
        "multi", "two", "three", "five", "six", "ten", "usd", "eur", "gbp", "inr",
        "jpy", "cad", "aud", "sgd", "chf", "aed", "offer", "offers", "provide",
        "provides", "support", "supports", "allow", "allows", "charge", "charges",
        "cost", "costs", "fee", "fees", "rate", "rates", "limit", "limits", "policy",
        "policies", "terms", "rules", "details", "benefits", "perks", "features",
        "current", "effective", "superseded", "expired", "tier", "tiers", "level",
        "much", "many", "long", "big", "small", "large", "full", "own", "only",
        "same", "different", "type", "types", "kind", "kinds", "way", "ways",
        "need", "want", "looking", "check", "find", "know", "explain", "list",
        "my", "your", "our", "their", "a", "an", "the", "this", "that", "one",
    }
)
_ENTITY_SKIP_WORDS: frozenset[str] = frozenset(
    {
        "i", "hi", "hello", "hey", "please", "thanks", "sorry", "yes", "no", "ok",
        "us", "uk", "eu",
        "horizon", "sandbox", "bank", "banking", "q", "a", "v1", "v2", "v3",
        "jan", "january", "feb", "february", "mar", "march", "apr", "april", "may",
        "jun", "june", "jul", "july", "aug", "august", "sep", "sept", "september",
        "oct", "october", "nov", "november", "dec", "december",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "usd", "eur", "gbp", "inr", "jpy", "cad", "aud", "sgd", "chf", "aed",
        "what", "how", "when", "where", "which", "who", "why", "can", "could", "would",
        "should", "does", "do", "did", "is", "are", "was", "were", "will", "if",
        "compare", "explain", "list", "tell", "show", "give", "describe", "check",
        "as", "in", "on", "for", "of", "to", "from", "with", "about", "by", "at",
        "before", "after", "prior", "during", "since", "until", "effective", "starting",
    }
)
_FEATURE_INQUIRY_RE = re.compile(
    r"(?i)\b(?:support|offer|accept|provide|allow|enable|have|carry|issue|"
    r"fee\s+for|fees\s+for|rate\s+for|rates\s+for|cost\s+of|charge\s+for)\s+"
    r"(?:a\s+|an\s+|the\s+)?([a-z0-9][a-z0-9'-]{2,})\b"
)
_LOCATION_PREPOSITIONS: frozenset[str] = frozenset({"to", "in", "from", "across", "visiting", "outside", "while"})
_INTERNATIONAL_CORPUS_HINTS: frozenset[str] = frozenset(
    {"abroad", "international", "foreign", "overseas", "worldwide", "travel", "residency", "passport", "kyc"}
)
_DOC_ID_TOKEN_RE = re.compile(r"^(?:POL|PROD|FAQ)-[A-Z0-9-]+$")
_CONFLICT_GENERIC_TOKENS: frozenset[str] = frozenset(
    {
        "fee", "rate", "limit", "card", "account", "loan", "bank", "horizon",
        "customer", "annual", "monthly", "daily", "per", "day", "year", "month",
        "usd", "standard", "minimum", "maximum", "apy", "apr", "amount", "charge",
    }
)


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        return None
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError:
        return None


def _version_tuple(version: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(version or "0"))
    return tuple(int(n) for n in nums) if nums else (0,)


def format_citation(meta: dict[str, Any]) -> str:
    """Format a verifiable inline citation string with optional real PDF page number."""
    page_val = int(meta.get("page", 0) or 0)
    page_part = f" | p.{page_val}" if page_val > 0 else ""
    return (
        f"[{meta['document_id']} | v{meta['version']} | "
        f"{meta['section']}{page_part} | Effective {meta['effective_date']}]"
    )


def extract_temporal_intent(
    query: str,
    *,
    today: date | None = None,
) -> tuple[date | None, bool]:
    """Extract an explicit historical/future `as_of_date` and version-diff intent from `query`."""
    current = today or settings.get_reference_date()
    is_version_diff = bool(_VERSION_DIFF_RE.search(query))

    # 1. Explicit ISO date (e.g. 2026-06-01)
    iso_match = _ISO_DATE_RE.search(query)
    if iso_match:
        parsed = _parse_iso_date(iso_match.group(0))
        if parsed is not None:
            # Handle "before 2026-07-15" -> 2026-07-14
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

    # 6. Year-level temporal references ("in 2025", "2027 wire fee")
    #    Skip single-year point-in-time narrowing when the query explicitly compares two years (e.g. "2024 to 2026")
    all_years = sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", query)})
    if is_version_diff and len(all_years) >= 2:
        return None, is_version_diff

    year_match = _YEAR_RE.search(query)
    if year_match:
        year_str = year_match.group(1) or year_match.group(2)
        if year_str:
            year = int(year_str)
            if year < current.year:
                return date(year, 12, 31), is_version_diff
            if year > current.year:
                return date(year, 12, 31), is_version_diff

    return None, is_version_diff


def _expand_query_for_dense(query: str) -> str:
    extras: list[str] = []
    for pattern, expansion in _DENSE_QUERY_EXPANSIONS:
        if pattern.search(query):
            extras.append(expansion)
    return f"{query} ({'; '.join(extras)})" if extras else query


def _token_variants(token: str) -> set[str]:
    """Return a token plus its stem and any configured banking synonym variants."""
    low = token.lower()
    stemmed = stem_token(low)
    variants: set[str] = {low, stemmed}
    for key in (low, stemmed):
        syns = BANKING_SYNONYMS.get(key)
        if syns:
            for syn in syns:
                variants.add(syn.lower())
                variants.add(stem_token(syn.lower()))
    return variants


def check_corpus_entity_grounding(
    query: str,
    top_chunks: list["RetrievedChunk"],
    corpus_vocab: set[str],
    *,
    corpus_chunk_texts: list[str] | None = None,
    corpus_segments: set[str] | None = None,
) -> str | None:
    """Data-driven out-of-corpus guard built directly from the indexed corpus vocabulary.

    Returns the ungrounded entity or product phrase if the query explicitly asks about an
    external institution, unsupported service, or unindexed `<modifier> <banking_noun>` product
    that does not exist in the eligible corpus; otherwise returns None.
    """
    if not corpus_vocab:
        return None

    # Build cleaned lowercase texts from the actual top retrieved chunks for phrase proximity grounding
    # (strip 'business day(s)' so settlement phrasing cannot falsely satisfy 'business account/card')
    raw_texts = [
        f"{c.product_name} {c.section} {c.segment} {c.text}" for c in top_chunks[:4]
    ] if top_chunks else (corpus_chunk_texts or [])
    cleaned_chunks = [re.sub(r"\bbusiness\s+days?\b", "", txt.lower()) for txt in raw_texts]
    segment_tokens = corpus_segments or {"retail", "premier", "wealth", "senior", "nri", "corporate", "salary"}

    def _in_vocab(word: str) -> bool:
        variants = _token_variants(word)
        if variants & corpus_vocab:
            return True
        # Handle pluralized acronyms like "NRIs" -> "nri"
        low_w = word.lower()
        if len(low_w) >= 4 and low_w.endswith("s") and low_w[:-1] in corpus_vocab:
            return True
        return False

    top_chunk_words = set(_WORD_RE.findall(cleaned_chunks[0])) if cleaned_chunks else set()
    top_supports_international = bool(top_chunk_words & _INTERNATIONAL_CORPUS_HINTS)
    top_ce = top_chunks[0].rerank_score if top_chunks else None

    def _pair_grounded(mod_word: str, head_word: str) -> bool:
        mod_vars = _token_variants(mod_word)
        head_vars = _token_variants(head_word)
        if not (mod_vars & corpus_vocab):
            return False

        # Customer segment + banking product noun is valid if both appear in the same eligible chunk
        if mod_vars & segment_tokens:
            for chunk_txt in cleaned_chunks:
                chunk_words = set(_WORD_RE.findall(chunk_txt))
                chunk_stems = {stem_token(w) for w in chunk_words}
                all_w = chunk_words | chunk_stems
                if (mod_vars & all_w) and (head_vars & all_w):
                    return True

        # General product modifier + head noun must co-occur within a tight 3-token window in the corpus
        for chunk_txt in cleaned_chunks:
            toks = _WORD_RE.findall(chunk_txt)
            stems = [stem_token(t) for t in toks]
            n = len(toks)
            for idx in range(n):
                if toks[idx] in mod_vars or stems[idx] in mod_vars:
                    lo = max(0, idx - 2)
                    hi = min(n, idx + 4)
                    for j in range(lo, hi):
                        if j != idx and (toks[j] in head_vars or stems[j] in head_vars):
                            return True
        return False

    # 1. Check `<modifier> <banking_head_noun>` product phrases (e.g. "auto insurance", "student checking",
    #    "balance transfer", "secured credit card", "business account", "cashier's check", "home equity")
    cleaned_query = re.sub(r"'s\b", "", query)
    q_words = [w.lower() for w in _WORD_RE.findall(cleaned_query)]
    for idx in range(1, len(q_words)):
        head = q_words[idx]
        mod = q_words[idx - 1]
        if mod in _GENERIC_MODIFIERS or mod.isdigit() or len(mod) <= 1:
            continue
        if head in _ATTRIBUTE_HEAD_NOUNS:
            # Attribute nouns like "notary fee": reject ONLY if modifier is completely absent from corpus_vocab
            if not _in_vocab(mod):
                return f"{mod} {head}"
            continue
        if head not in _BANKING_HEAD_NOUNS:
            continue
        if mod == "business" and idx + 1 < len(q_words) and q_words[idx + 1] in {"day", "days"}:
            continue
        if not _pair_grounded(mod, head):
            return f"{mod} {head}"

    # 2. Check unindexed external proper nouns & ALL-CAPS acronyms (zero hardcoded competitor lists)
    #    Skip harmless travel/country destinations when the top chunk already matches international/travel/KYC policy
    sentences = re.split(r"[.!?]+\s+", query.strip())
    for sent in sentences:
        raw_tokens = re.findall(r"[A-Za-z][A-Za-z0-9'-]*", sent)
        for pos, raw_tok in enumerate(raw_tokens):
            tok = raw_tok[:-2] if raw_tok.lower().endswith("'s") else raw_tok
            if len(tok) <= 1 or _DOC_ID_TOKEN_RE.match(tok):
                continue
            low = tok.lower()
            if low in _ENTITY_SKIP_WORDS or low in _GENERIC_MODIFIERS:
                continue
            if pos >= 2 and raw_tokens[pos - 2].lower() in {"i", "name"} and raw_tokens[pos - 1].lower() in {"am", "is"}:
                continue
            # Preserve travel/abroad destination queries ("travelling to France", "debit card in Japan")
            prev_word = raw_tokens[pos - 1].lower() if pos > 0 else ""
            next_word = raw_tokens[pos + 1].lower() if pos + 1 < len(raw_tokens) else ""
            if (
                (prev_word in _LOCATION_PREPOSITIONS or next_word in {"citizen", "citizens", "resident", "residents"})
                and top_supports_international
                and (top_ce is None or top_ce >= -2.5)
            ):
                continue
            is_all_caps_acronym = tok.isupper() and len(tok) >= 2 and tok.isalpha()
            is_mid_sentence_proper = pos > 0 and tok[0].isupper() and any(ch.islower() for ch in tok[1:])
            if (is_all_caps_acronym or is_mid_sentence_proper) and not _in_vocab(low):
                return tok

    # 3. Check explicit lowercase feature/service inquiry ("support zelle", "offer 401k", "fee for cashier")
    for m in _FEATURE_INQUIRY_RE.finditer(query):
        candidate = m.group(1).strip("'").lower()
        if candidate.endswith("'s"):
            candidate = candidate[:-2]
        # Skip verb gerunds ("replacing a lost card", "wiring money") and stem-prefix matches ("replac" -> "replacement")
        if candidate.endswith("ing") and candidate not in {"checking", "trading", "leasing", "banking"}:
            continue
        stem = stem_token(candidate)
        has_stem_prefix = len(stem) >= 5 and any(v.startswith(stem) for v in corpus_vocab)
        if (
            len(candidate) >= 3
            and candidate not in _GENERIC_MODIFIERS
            and candidate not in _ENTITY_SKIP_WORDS
            and not _in_vocab(candidate)
            and not has_stem_prefix
        ):
            return candidate

    return None


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    text: str
    score: float
    dense_score: float
    document_id: str
    source: str
    version: str
    effective_date: str
    validity_status: str
    section: str
    page: int | None
    product_name: str
    product_category: str
    segment: str
    superseded_by: str
    conflict_group: str
    citation: str
    expiry_date: str = ""
    bm25_score: float = 0.0
    rerank_score: float | None = None
    hybrid_score: float = 0.0

    def to_citation_dict(self) -> dict[str, Any]:
        snippet = self.text.strip()
        if len(snippet) > 360:
            snippet = snippet[:357].rstrip() + "..."
        out: dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "source": self.source,
            "version": self.version,
            "effective_date": self.effective_date,
            "validity_status": self.validity_status,
            "section": self.section,
            "page": self.page,
            "product_name": self.product_name,
            "product_category": self.product_category,
            "segment": self.segment,
            "score": round(self.score, 4),
            "citation": self.citation,
            "snippet": snippet,
        }
        if self.rerank_score is not None:
            out["rerank_score"] = round(self.rerank_score, 4)
        return out


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    chunks: list[RetrievedChunk]
    obsolete_chunks: list[RetrievedChunk]
    abstain: bool
    abstain_reason: str | None
    superseded_notice: str | None
    conflict_detected: bool
    is_comparison: bool
    latency_ms: float
    as_of_date: str | None = None


def detect_active_numeric_conflicts(
    chunks: list[RetrievedChunk],
    query: str,
    *,
    is_comparison: bool = False,
) -> tuple[bool, str | None]:
    """Detect incompatible `$` fee/limit or `%` rate figures across distinct ACTIVE documents."""
    if len(chunks) < 2 or is_comparison:
        return False, None

    q_terms = set(tokenize_text(query, expand_synonyms=False))
    q_specific = q_terms - _CONFLICT_GENERIC_TOKENS

    # Pass 1: Same product_name across >=2 distinct ACTIVE documents
    by_product: dict[str, list[RetrievedChunk]] = {}
    for chunk in chunks:
        if chunk.validity_status == "ACTIVE" and chunk.score >= 0.48:
            by_product.setdefault(chunk.product_name.lower(), []).append(chunk)

    for _prod, prod_chunks in by_product.items():
        if len({c.document_id for c in prod_chunks}) < 2:
            continue
        metric_vals: dict[str, set[str]] = {}
        for chunk in prod_chunks:
            for line in chunk.text.splitlines():
                line_terms = set(tokenize_text(line, expand_synonyms=False))
                if not (line_terms & q_terms):
                    continue
                vals = _MONETARY_OR_RATE_RE.findall(line)
                if len(vals) == 1:
                    metric_vals.setdefault(chunk.document_id, set()).add(vals[0])
        if len(metric_vals) >= 2:
            val_sets = list(metric_vals.values())
            if val_sets[0] and val_sets[1] and val_sets[0].isdisjoint(val_sets[1]):
                doc_list = ", ".join(sorted(metric_vals.keys()))
                return (
                    True,
                    f"Active documents ({doc_list}) report conflicting figures for this policy topic.",
                )

    # Pass 2: Cross-document same-product-family metric conflict (e.g., two Debit Card docs contradicting
    # the SAME tier's limit/fee). Track tier qualifiers per line so distinct tiers (Classic vs Gold vs Platinum)
    # are never misclassified as contradictions.
    generic_prod_words = {
        "horizon", "sandbox", "bank", "everyday", "premier", "rewards", "account", "accounts",
        "loan", "loans", "card", "cards", "policy", "guide", "brochure", "handbook", "scheme",
        "credit", "tier", "tiers", "special", "standard", "banking", "customer", "retail",
    }
    tier_words = {"classic", "gold", "platinum", "premier", "retail", "senior", "nri", "salary"}
    if len(q_specific) >= 2:
        by_category: dict[str, list[RetrievedChunk]] = {}
        for chunk in chunks:
            if chunk.validity_status == "ACTIVE" and chunk.score >= 0.52:
                by_category.setdefault(chunk.product_category.lower(), []).append(chunk)

        for _cat, cat_chunks in by_category.items():
            if len({c.document_id for c in cat_chunks}) < 2:
                continue
            metric_by_doc_tier: dict[tuple[str, frozenset[str]], tuple[set[str], set[str]]] = {}
            for chunk in cat_chunks:
                prod_family = {
                    stem_token(w)
                    for w in _WORD_RE.findall(chunk.product_name.lower())
                    if w not in generic_prod_words and len(w) > 2
                }
                header_terms = set(tokenize_text(f"{chunk.product_name} {chunk.section}", expand_synonyms=False))
                header_tiers = frozenset(header_terms & tier_words)
                for line in chunk.text.splitlines():
                    line_terms = set(tokenize_text(line, expand_synonyms=False))
                    matched_specific = (line_terms | header_terms) & q_specific
                    if len(matched_specific) >= 2 and (line_terms & q_specific):
                        vals = _MONETARY_OR_RATE_RE.findall(line)
                        if len(vals) == 1:
                            line_tiers = frozenset(line_terms & tier_words) or header_tiers
                            key = (chunk.document_id, line_tiers)
                            entry = metric_by_doc_tier.setdefault(key, (prod_family, set()))
                            entry[1].add(vals[0])
            items = list(metric_by_doc_tier.items())
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    (doc_a, tiers_a), (fam_a, vals_a) = items[i]
                    (doc_b, tiers_b), (fam_b, vals_b) = items[j]
                    if doc_a == doc_b:
                        continue
                    # Only compare matching tier scopes (e.g. both Premier/Platinum or both untiered)
                    if tiers_a != tiers_b:
                        continue
                    if (fam_a & fam_b) and vals_a and vals_b and vals_a.isdisjoint(vals_b):
                        doc_list = ", ".join(sorted([doc_a, doc_b]))
                        return (
                            True,
                            f"Active documents ({doc_list}) report conflicting figures for this policy metric.",
                        )

    return False, None


class BankingRAGRetriever:
    """True Hybrid (Dense Chroma HNSW + BM25Okapi + RRF + CrossEncoder) & Temporally Version-Aware RAG Retriever."""

    ACTIVE_RELEVANCE_THRESHOLD: float = settings.rag_active_threshold
    DENSE_FLOOR_THRESHOLD: float = settings.rag_dense_floor
    CHUNK_SCORE_FLOOR: float = settings.rag_chunk_floor
    INACTIVE_MATCH_THRESHOLD: float = settings.rag_inactive_threshold
    RRF_K: int = 60

    def __init__(
        self,
        chroma_path: Path | None = None,
        collection_name: str = "banking_knowledge_base",
    ) -> None:
        self._chroma_path = chroma_path if chroma_path is not None else settings.get_chroma_path()
        self._collection_name = collection_name
        self._embed_fn = LocalSentenceTransformerEmbeddingFunction()
        self._client = chromadb.PersistentClient(path=str(self._chroma_path))
        self._collection = self._client.get_or_create_collection(
            name=self._collection_name,
            embedding_function=self._embed_fn,
            metadata={"hnsw:space": "cosine"},
        )
        # Thread-safe cached corpus snapshot invalidated via manifest fingerprint + chunk count
        self._index_lock = threading.Lock()
        self._cached_signature: tuple[int, str] | None = None
        self._cached_count: int = 0
        self._cached_ids: list[str] = []
        self._cached_docs: dict[str, str] = {}
        self._cached_metas: dict[str, dict[str, Any]] = {}
        self._cached_embeddings: dict[str, np.ndarray] = {}
        self._bm25: BM25Index | None = None
        self._superseded_by_map: dict[str, str] = {}
        self._corpus_products: set[str] = set()
        self._corpus_segments: set[str] = set()
        self._chunk_vocab: dict[str, set[str]] = {}

    def _reconnect_collection(self) -> None:
        self._client = chromadb.PersistentClient(path=str(self._chroma_path))
        self._collection = self._client.get_or_create_collection(
            name=self._collection_name,
            embedding_function=self._embed_fn,
            metadata={"hnsw:space": "cosine"},
        )

    def chunk_count(self) -> int:
        try:
            return int(self._collection.count())
        except Exception:
            # Self-heal across Chroma NotFoundError (external reset=True) or stopped Rust bindings
            self._reconnect_collection()
            return int(self._collection.count())

    def _compute_cache_signature(self, count: int) -> tuple[int, str]:
        """Return a change-sensitive signature combining chunk count and manifest/content digest."""
        manifest_path = self._chroma_path / _MANIFEST_FILENAME
        if manifest_path.exists():
            try:
                raw = manifest_path.read_bytes()
                return (count, hashlib.sha256(raw).hexdigest())
            except OSError:
                pass
        # Fallback if a custom Chroma directory was populated without .corpus_manifest.json
        snap = self._collection.get(include=["metadatas"])
        ids = [str(i) for i in (snap.get("ids") or [])]
        metas = snap.get("metadatas") or []
        digest_src = "|".join(
            f"{cid}:{str((m or {}).get('content_hash', ''))}:{str((m or {}).get('validity_status', ''))}"
            for cid, m in sorted(zip(ids, metas, strict=False))
        )
        return (count, hashlib.sha256(digest_src.encode("utf-8")).hexdigest())

    def _ensure_index_loaded(self) -> None:
        with self._index_lock:
            count = self.chunk_count()
            sig = self._compute_cache_signature(count)
            if sig == self._cached_signature and self._bm25 is not None:
                return
            self._cached_signature = sig
            self._cached_count = count
            if count == 0:
                self._cached_ids = []
                self._cached_docs = {}
                self._cached_metas = {}
                self._cached_embeddings = {}
                self._bm25 = BM25Index([], [])
                self._superseded_by_map = {}
                self._corpus_products = set()
                self._corpus_segments = set()
                self._chunk_vocab = {}
                return

            snapshot = self._collection.get(include=["documents", "metadatas", "embeddings"])
            ids = [str(i) for i in (snapshot.get("ids") or [])]
            docs = [str(d) for d in (snapshot.get("documents") or [])]
            metas = [dict(m or {}) for m in (snapshot.get("metadatas") or [])]
            embs = snapshot.get("embeddings")

            self._cached_ids = ids
            self._cached_docs = dict(zip(ids, docs, strict=False))
            self._cached_metas = dict(zip(ids, metas, strict=False))
            self._cached_embeddings = {}
            if embs is not None:
                for cid, vec in zip(ids, embs, strict=False):
                    arr = np.asarray(vec, dtype=np.float32)
                    norm = float(np.linalg.norm(arr))
                    self._cached_embeddings[cid] = (arr / norm) if norm > 0 else arr

            searchable_texts = [
                f"{m.get('document_id', '')} {m.get('product_name', '')} {m.get('section', '')} "
                f"{m.get('segment', '')} {d}"
                for d, m in zip(docs, metas, strict=False)
            ]
            self._bm25 = BM25Index(ids, searchable_texts)

            self._superseded_by_map = {}
            self._corpus_products = set()
            self._corpus_segments = {"retail", "premier", "wealth", "senior", "nri", "corporate", "salary"}
            self._chunk_vocab = {}
            for cid, doc_text, meta in zip(ids, docs, metas, strict=False):
                doc_id = str(meta.get("document_id", ""))
                sup = str(meta.get("superseded_by", "") or "").strip()
                if doc_id and sup:
                    self._superseded_by_map[doc_id] = sup
                prod = str(meta.get("product_name", "") or "").strip()
                if prod:
                    self._corpus_products.add(prod)
                seg_raw = str(meta.get("segment", "") or "").lower()
                for seg_tok in _WORD_RE.findall(seg_raw):
                    if seg_tok not in {"all", "and"}:
                        self._corpus_segments.add(seg_tok)
                        self._corpus_segments.add(stem_token(seg_tok))

                blob = f"{doc_id} {prod} {meta.get('section', '')} {seg_raw} {doc_text}".lower()
                words = set(_WORD_RE.findall(blob))
                self._chunk_vocab[cid] = words | {stem_token(w) for w in words}

    def _resolve_terminal_replacement(self, old_doc_id: str) -> str | None:
        """Follow multi-hop supersession chain (v1 -> v2 -> v3) safely with cycle detection."""
        visited: set[str] = {old_doc_id}
        curr = self._superseded_by_map.get(old_doc_id)
        if not curr:
            return None
        while curr and curr in self._superseded_by_map and self._superseded_by_map[curr] not in visited:
            visited.add(curr)
            curr = self._superseded_by_map[curr]
        return curr

    def _is_chunk_effective_on(
        self,
        meta: dict[str, Any],
        *,
        ref_date: date,
        today: date,
        include_inactive: bool,
        is_historical_or_future: bool,
        has_explicit_as_of: bool,
        max_version_diff_year: int | None = None,
    ) -> bool:
        status = str(meta.get("validity_status", "ACTIVE")).upper()
        if status == "CONFLICTING":
            return False

        eff = _parse_iso_date(str(meta.get("effective_date", "")))
        exp = _parse_iso_date(str(meta.get("expiry_date", "")))

        if include_inactive:
            if has_explicit_as_of:
                if eff is not None and eff > ref_date:
                    return False
                if ref_date < today and status == "UPCOMING":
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

        # Explicit point-in-time query (past): select docs whose [effective_date, expiry_date] covers ref_date
        if ref_date < today:
            if status == "UPCOMING":
                return False
            if eff is not None and eff > ref_date:
                return False
            if exp is not None and ref_date > exp:
                return False
            return True

        # Future point-in-time query (ref_date > today): allow UPCOMING or ACTIVE docs active by ref_date
        if status in {"EXPIRED", "SUPERSEDED"}:
            return False
        if eff is not None and eff > ref_date:
            return False
        if exp is not None and ref_date > exp:
            return False
        return True

    def _query_chroma_dense(
        self,
        q_vec: np.ndarray,
        *,
        allowed_ids: set[str],
        n_results: int,
        chroma_where: dict[str, Any] | None = None,
    ) -> tuple[list[tuple[str, float]], dict[str, float]]:
        """Execute real ChromaDB HNSW vector search via `collection.query()` filtered to `allowed_ids`."""
        total = self._cached_count
        if total == 0 or not allowed_ids:
            return [], {}

        # Request enough HNSW neighbors so temporal/eligibility post-filtering preserves full recall
        fetch_n = min(total, max(n_results * 3, 40))
        try:
            query_kwargs: dict[str, Any] = {
                "query_embeddings": [q_vec.tolist()],
                "n_results": fetch_n,
                "include": ["distances"],
            }
            if chroma_where:
                query_kwargs["where"] = chroma_where
            raw = self._collection.query(**query_kwargs)
            q_ids = [str(cid) for cid in ((raw.get("ids") or [[]])[0])]
            q_dists = list((raw.get("distances") or [[]])[0])
        except Exception as exc:
            logger.warning("Chroma collection.query failed (%s); falling back to cached vector lookup.", exc)
            q_ids, q_dists = [], []

        dense_score_map: dict[str, float] = {}
        dense_pairs: list[tuple[str, float]] = []
        for cid, dist in zip(q_ids, q_dists, strict=False):
            if cid not in allowed_ids:
                continue
            sim = max(0.0, min(1.0, 1.0 - float(dist)))
            dense_score_map[cid] = sim
            dense_pairs.append((cid, sim))

        # If narrow temporal/product eligibility left fewer than n_results from the broad HNSW pull,
        # backfill exact cosine scores over remaining allowed_ids so small windows retain full accuracy
        if len(dense_pairs) < min(len(allowed_ids), n_results):
            for cid in allowed_ids:
                if cid in dense_score_map:
                    continue
                vec = self._cached_embeddings.get(cid)
                if vec is None:
                    continue
                sim = max(0.0, min(1.0, float(np.dot(q_vec, vec))))
                dense_score_map[cid] = sim
                dense_pairs.append((cid, sim))

        dense_pairs.sort(key=lambda pair: pair[1], reverse=True)
        return dense_pairs[: max(n_results, 20)], dense_score_map

    def _hybrid_search(
        self,
        query: str,
        *,
        allowed_ids: set[str],
        n_results: int = 20,
        prefer_newest: bool = True,
        chroma_where: dict[str, Any] | None = None,
        use_reranker: bool = True,
    ) -> list[RetrievedChunk]:
        """Fuse Chroma HNSW dense search + BM25Okapi via RRF, then refine with CrossEncoder reranking."""
        if not allowed_ids or self._bm25 is None:
            return []

        dense_query = _expand_query_for_dense(query)
        model = get_sentence_transformer()
        q_vec = np.asarray(
            model.encode([dense_query], normalize_embeddings=True, show_progress_bar=False)[0],
            dtype=np.float32,
        )

        # 1. Real ChromaDB HNSW vector search (`collection.query()`)
        dense_top, dense_score_map = self._query_chroma_dense(
            q_vec,
            allowed_ids=allowed_ids,
            n_results=max(n_results, 20),
            chroma_where=chroma_where,
        )
        dense_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _) in enumerate(dense_top)}

        # 2. Independent BM25Okapi lexical search with query-term coverage over allowed chunks
        bm25_top = self._bm25.score_query_with_coverage(query, top_k=max(n_results, 20), allowed_ids=allowed_ids)
        bm25_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _, _) in enumerate(bm25_top)}
        bm25_raw_map: dict[str, float] = {cid: raw for cid, raw, _ in bm25_top}
        bm25_cov_map: dict[str, float] = {cid: cov for cid, _, cov in bm25_top}
        # Floor max_bm25 at 8.0 so tiny 1-document historical windows cannot normalize noise to 1.0
        max_bm25 = max([s for _, s, _ in bm25_top] + [8.0])

        # 3. Union of Dense + BM25 candidates fused via Reciprocal Rank Fusion
        candidate_ids = list(dict.fromkeys([cid for cid, _ in dense_top] + [cid for cid, _, _ in bm25_top]))
        q_lower = query.lower()
        max_rrf = 2.0 / (self.RRF_K + 1)

        prelim: list[tuple[str, float, float, float]] = []
        for cid in candidate_ids:
            meta = self._cached_metas[cid]
            d_sim = dense_score_map.get(cid)
            if d_sim is None:
                vec = self._cached_embeddings.get(cid)
                d_sim = max(0.0, min(1.0, float(np.dot(q_vec, vec)))) if vec is not None else 0.0
            b_raw = bm25_raw_map.get(cid, 0.0)
            b_cov = bm25_cov_map.get(cid, 0.0)
            b_norm = min(1.0, (b_raw / max_bm25) * (0.25 + 0.75 * b_cov)) if b_raw > 0 else 0.0

            rrf_val = 0.0
            if cid in dense_rank:
                rrf_val += 1.0 / (self.RRF_K + dense_rank[cid])
            if cid in bm25_rank:
                rrf_val += 1.0 / (self.RRF_K + bm25_rank[cid])
            rrf_norm = min(1.0, rrf_val / max_rrf) * (0.35 + 0.65 * max(d_sim, b_cov))

            combined = 0.56 * d_sim + 0.24 * b_norm + 0.20 * rrf_norm

            doc_id = str(meta["document_id"])
            prod_name = str(meta["product_name"])
            if doc_id.lower() in q_lower:
                combined += 0.12
            elif prod_name.lower() in q_lower:
                combined += 0.08
            else:
                aliases = _PRODUCT_ALIASES.get(prod_name, ())
                if any(alias in q_lower for alias in aliases):
                    combined += 0.06

            prelim.append((cid, min(1.0, combined), d_sim, b_norm))

        prelim.sort(key=lambda item: item[1], reverse=True)

        # 4. Local Cross-Encoder neural reranking over top-8 fused candidates (keeps p95 latency well under 250ms on CPU)
        rerank_logits: dict[str, float] = {}
        reranker = get_cross_encoder() if use_reranker else None
        if reranker is not None and prelim:
            rerank_slice = prelim[: min(len(prelim), 8)]
            pairs = [(dense_query, self._cached_docs[cid]) for cid, _, _, _ in rerank_slice]
            try:
                raw_logits = reranker.predict(pairs, show_progress_bar=False)
                for (cid, _, _, _), logit in zip(rerank_slice, raw_logits, strict=False):
                    rerank_logits[cid] = float(logit)
            except Exception as exc:
                logger.warning("CrossEncoder reranking skipped due to runtime error: %s", exc)

        rerank_probs: dict[str, float] = {
            cid: 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, logit)) / 2.2))
            for cid, logit in rerank_logits.items()
        }
        # Cap un-reranked tail candidates (rank 9+) strictly on the same calibrated scale so they can
        # NEVER leapfrog negative-logit reranked top-8 candidates or disable the CrossEncoder gate
        tail_ce_prob = min(0.15, min(rerank_probs.values())) if rerank_probs else 0.0

        results: list[RetrievedChunk] = []
        for cid, base_score, d_sim, b_norm in prelim:
            meta = self._cached_metas[cid]
            text = self._cached_docs[cid]
            doc_id = str(meta["document_id"])
            prod_name = str(meta["product_name"])
            logit = rerank_logits.get(cid)
            if rerank_logits:
                ce_prob = rerank_probs[cid] if cid in rerank_probs else tail_ce_prob
                final_score = min(1.0, 0.72 * base_score + 0.28 * ce_prob)
            else:
                final_score = base_score

            page_raw = int(meta.get("page", 0) or 0)
            results.append(
                RetrievedChunk(
                    chunk_id=cid,
                    text=text,
                    score=final_score,
                    hybrid_score=base_score,
                    dense_score=d_sim,
                    bm25_score=b_norm,
                    rerank_score=logit,
                    document_id=doc_id,
                    source=str(meta["source"]),
                    version=str(meta["version"]),
                    effective_date=str(meta["effective_date"]),
                    expiry_date=str(meta.get("expiry_date", "")),
                    validity_status=str(meta["validity_status"]),
                    section=str(meta["section"]),
                    page=page_raw if page_raw > 0 else None,
                    product_name=prod_name,
                    product_category=str(meta["product_category"]),
                    segment=str(meta["segment"]),
                    superseded_by=str(meta.get("superseded_by", "")),
                    conflict_group=str(meta.get("conflict_group", "")),
                    citation=format_citation(meta),
                )
            )

        if prefer_newest:
            results.sort(
                key=lambda c: (round(c.score, 4), c.effective_date, _version_tuple(c.version)),
                reverse=True,
            )
        else:
            results.sort(key=lambda c: c.score, reverse=True)
        return results

    def _detect_compared_products(self, query: str) -> list[str]:
        """Dynamically detect 2+ corpus products/policies named in a comparison query."""
        q_lower = query.lower()
        found: list[str] = []

        for prod in sorted(self._corpus_products):
            prod_l = prod.lower()
            if prod_l in q_lower and prod not in found:
                found.append(prod)

        for canonical, aliases in _PRODUCT_ALIASES.items():
            if canonical in found:
                continue
            if canonical in self._corpus_products and any(alias in q_lower for alias in aliases):
                found.append(canonical)
        return found

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        category: str | None = None,
        include_inactive: bool = False,
        customer_segment: str | None = None,
        card_tiers: list[str] | None = None,
        as_of_date: str | None = None,
    ) -> RetrievalResult:
        """Execute hybrid Dense+BM25+RRF+CrossEncoder retrieval with temporal versioning, conflict, and abstention guards."""
        started = time.perf_counter()
        self._ensure_index_loaded()

        # Strictly validate explicit as_of_date instead of silently falling back to today
        explicit_date: date | None = None
        if as_of_date is not None and as_of_date.strip():
            explicit_date = _parse_iso_date(as_of_date)
            if explicit_date is None:
                raise ValueError(
                    f"Invalid as_of_date '{as_of_date}'. Expected ISO calendar format YYYY-MM-DD."
                )

        if self._cached_count == 0:
            return RetrievalResult(
                query=query,
                chunks=[],
                obsolete_chunks=[],
                abstain=True,
                abstain_reason="EMPTY_CORPUS",
                superseded_notice=None,
                conflict_detected=False,
                is_comparison=False,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=as_of_date,
            )

        today = settings.get_reference_date()
        inferred_date, is_version_diff = extract_temporal_intent(query, today=today)
        ref_date = explicit_date or inferred_date or today
        # Passing as_of_date == today stays in current-policy mode so conflict & expired guards stay active!
        is_historical_or_future = ref_date != today
        ref_date_str = ref_date.strftime("%Y-%m-%d")

        compared_products = self._detect_compared_products(query)
        is_comparison = bool(_COMPARISON_RE.search(query)) or len(compared_products) >= 2

        cat_filter = category.strip().lower() if category else None
        chroma_where = {"product_category": cat_filter} if cat_filter else None
        mentioned_years = [int(y) for y in re.findall(r"\b(20\d{2})\b", query)]
        max_version_diff_year = (
            (max(mentioned_years) if mentioned_years else today.year)
            if is_version_diff
            else None
        )

        # Partition corpus chunk IDs cleanly honoring category + temporal effective window
        eligible_ids: set[str] = set()
        inactive_ids: set[str] = set()
        for cid, meta in self._cached_metas.items():
            if cat_filter and str(meta.get("product_category", "")).lower() != cat_filter:
                continue
            status = str(meta.get("validity_status", "ACTIVE")).upper()
            if status in {"SUPERSEDED", "EXPIRED", "CONFLICTING", "UPCOMING"}:
                inactive_ids.add(cid)
            if self._is_chunk_effective_on(
                meta,
                ref_date=ref_date,
                today=today,
                include_inactive=include_inactive or is_version_diff,
                is_historical_or_future=is_historical_or_future,
                has_explicit_as_of=explicit_date is not None,
                max_version_diff_year=max_version_diff_year,
            ):
                eligible_ids.add(cid)

        # When ref_date >= today (including wall-clock roll-forward when today >= UPCOMING effective_date),
        # prefer newly effective UPCOMING versions over older ACTIVE versions of the same product
        if ref_date >= today and not (include_inactive or is_version_diff):
            rolled_products = {
                str(self._cached_metas[cid].get("product_name", ""))
                for cid in eligible_ids
                if str(self._cached_metas[cid].get("validity_status", "")).upper() == "UPCOMING"
            }
            if rolled_products:
                eligible_ids = {
                    cid
                    for cid in eligible_ids
                    if not (
                        str(self._cached_metas[cid].get("product_name", "")) in rolled_products
                        and str(self._cached_metas[cid].get("validity_status", "")).upper() != "UPCOMING"
                    )
                }

        active_candidates = self._hybrid_search(
            query,
            allowed_ids=eligible_ids,
            n_results=max(top_k * 3, 20),
            chroma_where=chroma_where,
            use_reranker=True,
        )

        # Soft personalization boost for verified customer segment / card tiers (card tiers ONLY boost cards!)
        q_lower = query.lower()
        is_personal_benefit_q = any(
            kw in q_lower
            for kw in ("my ", "for me", "apply to me", "do i ", "am i ", "my tier", "my card", "my segment")
        )
        if is_personal_benefit_q and (customer_segment or card_tiers) and active_candidates:
            seg_lower = (customer_segment or "").lower()
            tier_tokens = [t.lower() for t in (card_tiers or []) if t]
            boosted: list[RetrievedChunk] = []
            for item in active_candidates:
                bonus = 0.0
                if seg_lower and (
                    seg_lower in item.segment.lower()
                    or seg_lower in item.section.lower()
                    or seg_lower in item.product_name.lower()
                ):
                    bonus += 0.08
                if item.product_category == "cards" and any(
                    tok.split()[0] in f"{item.product_name} {item.section}".lower() for tok in tier_tokens
                ):
                    bonus += 0.07
                if bonus > 0.0:
                    boosted.append(
                        RetrievedChunk(
                            **{**item.__dict__, "score": min(1.0, item.score + bonus)}
                        )
                    )
                else:
                    boosted.append(item)
            boosted.sort(key=lambda c: (c.score, c.effective_date), reverse=True)
            active_candidates = boosted

        # Comparison coverage: guarantee round-robin top-1 representation of every compared product/policy
        if is_comparison and len(compared_products) >= 2:
            primary_picks: list[RetrievedChunk] = []
            secondary_picks: list[RetrievedChunk] = []
            picked_ids: set[str] = set()
            for prod in compared_products:
                prod_ids = {
                    cid
                    for cid in eligible_ids
                    if str(self._cached_metas[cid].get("product_name", "")) == prod
                }
                if not prod_ids:
                    continue
                prod_where = {"product_name": prod} if not cat_filter else {"$and": [{"product_category": cat_filter}, {"product_name": prod}]}
                per_prod = self._hybrid_search(
                    query,
                    allowed_ids=prod_ids,
                    n_results=3,
                    chroma_where=prod_where,
                    use_reranker=False,
                )
                if per_prod and per_prod[0].chunk_id not in picked_ids:
                    primary_picks.append(per_prod[0])
                    picked_ids.add(per_prod[0].chunk_id)
                if len(per_prod) > 1 and per_prod[1].chunk_id not in picked_ids:
                    secondary_picks.append(per_prod[1])
                    picked_ids.add(per_prod[1].chunk_id)

            primary_picks.sort(key=lambda c: (c.score, c.effective_date), reverse=True)
            secondary_picks.sort(key=lambda c: (c.score, c.effective_date), reverse=True)
            remainder = [c for c in active_candidates if c.chunk_id not in picked_ids]
            active_candidates = primary_picks + secondary_picks + remainder

        # Query non-ACTIVE documents for conflict, expired-only, upcoming, and supersession awareness
        inactive_candidates = self._hybrid_search(
            query,
            allowed_ids=inactive_ids,
            n_results=8,
            chroma_where=chroma_where,
            use_reranker=False,
        )

        best_active = active_candidates[0] if active_candidates else None
        best_inactive = inactive_candidates[0] if inactive_candidates else None

        conflict_chunks = [c for c in inactive_candidates if c.validity_status == "CONFLICTING"]
        expired_chunks = [c for c in inactive_candidates if c.validity_status == "EXPIRED"]
        superseded_chunks = [c for c in inactive_candidates if c.validity_status == "SUPERSEDED"]
        upcoming_chunks = [c for c in inactive_candidates if c.validity_status == "UPCOMING"]

        # 1. Explicit pre-tagged CONFLICTING sources check (enforced on any ref_date where conflict docs are effective)
        active_baseline = best_active.hybrid_score if best_active is not None else 0.0
        effective_conflicts = [
            c
            for c in conflict_chunks
            if (_parse_iso_date(c.effective_date) is None or _parse_iso_date(c.effective_date) <= ref_date)
        ]
        if (
            not is_version_diff
            and effective_conflicts
            and effective_conflicts[0].score >= self.INACTIVE_MATCH_THRESHOLD
            and effective_conflicts[0].dense_score >= 0.42
            and (not expired_chunks or effective_conflicts[0].score >= expired_chunks[0].score)
            and (best_active is None or effective_conflicts[0].score > active_baseline + 0.03)
        ):
            conflict_group = effective_conflicts[0].conflict_group
            group_chunks = [c for c in effective_conflicts if c.conflict_group == conflict_group] or effective_conflicts[:2]
            return RetrievalResult(
                query=query,
                chunks=[],
                obsolete_chunks=group_chunks[:3],
                abstain=True,
                abstain_reason="CONFLICTING_SOURCES",
                superseded_notice=(
                    "Conflicting policy schedules were found for this topic; abstaining until reconciled."
                ),
                conflict_detected=True,
                is_comparison=is_comparison,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=ref_date_str,
            )

        # 2. Content-level active numeric conflict detection ($ amounts and % rates)
        if not is_historical_or_future and not is_version_diff and active_candidates:
            has_active_conflict, conflict_msg = detect_active_numeric_conflicts(
                active_candidates[:5],
                query,
                is_comparison=is_comparison,
            )
            if has_active_conflict:
                return RetrievalResult(
                    query=query,
                    chunks=[],
                    obsolete_chunks=active_candidates[:2],
                    abstain=True,
                    abstain_reason="CONFLICTING_SOURCES",
                    superseded_notice=conflict_msg,
                    conflict_detected=True,
                    is_comparison=is_comparison,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    as_of_date=ref_date_str,
                )

        # 3. Expired-only check (apples-to-apples hybrid score + dense floor; enforced whenever ref_date > expiry_date)
        already_expired = [
            c
            for c in expired_chunks
            if (_parse_iso_date(c.expiry_date) is None or ref_date > _parse_iso_date(c.expiry_date))
        ]
        if (
            not is_version_diff
            and already_expired
            and already_expired[0].score >= self.INACTIVE_MATCH_THRESHOLD
            and already_expired[0].dense_score >= 0.50
            and (best_active is None or already_expired[0].score > active_baseline + 0.04)
        ):
            return RetrievalResult(
                query=query,
                chunks=[],
                obsolete_chunks=already_expired[:2],
                abstain=True,
                abstain_reason="OBSOLETE_SOURCE_ONLY",
                superseded_notice=(
                    f"Only an EXPIRED document ({already_expired[0].document_id} v{already_expired[0].version}, "
                    f"effective {already_expired[0].effective_date}"
                    f"{', expired ' + already_expired[0].expiry_date if already_expired[0].expiry_date else ''}) "
                    "matches this query; no active policy exists."
                ),
                conflict_detected=False,
                is_comparison=is_comparison,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=ref_date_str,
            )

        # 4. Multi-layer OOC abstention: Hybrid thresholds + CrossEncoder logit gate + Corpus vocabulary grounding
        multi_product_comparison = is_comparison and len(compared_products) >= 2
        strong_bm25_rescue = (
            best_active is not None
            and best_active.bm25_score >= 0.65
            and best_active.dense_score >= 0.25
        )
        # Evaluate the best CrossEncoder logit across top-3 active candidates so personalization
        # boosting a tier-specific card above a general handbook chunk never triggers false abstention
        best_ce_logit = max(
            (c.rerank_score for c in active_candidates[:3] if c.rerank_score is not None),
            default=None,
        )
        reranker_rejected = (
            not multi_product_comparison
            and best_active is not None
            and best_ce_logit is not None
            and best_ce_logit < settings.rag_reranker_min_logit
            and best_active.dense_score < 0.62
        )
        effective_active_threshold = 0.36 if multi_product_comparison else self.ACTIVE_RELEVANCE_THRESHOLD
        below_threshold = (
            best_active is None
            or best_active.score < effective_active_threshold
            or (best_active.dense_score < self.DENSE_FLOOR_THRESHOLD and not strong_bm25_rescue)
            or reranker_rejected
        )

        # Build corpus vocabulary dynamically from the active eligible chunks for general OOC entity grounding
        ungrounded_entity: str | None = None
        if best_active is not None and not below_threshold:
            eligible_vocab: set[str] = set()
            eligible_texts: list[str] = []
            for cid in eligible_ids:
                eligible_vocab.update(self._chunk_vocab.get(cid, ()))
                eligible_texts.append(self._cached_docs.get(cid, ""))
            ungrounded_entity = check_corpus_entity_grounding(
                query,
                active_candidates[:5],
                eligible_vocab,
                corpus_chunk_texts=eligible_texts,
                corpus_segments=self._corpus_segments,
            )

        if below_threshold or ungrounded_entity is not None:
            obsolete_fallback = (
                [best_inactive]
                if (
                    not is_version_diff
                    and ungrounded_entity is None
                    and best_inactive is not None
                    and best_inactive.validity_status == "EXPIRED"
                    and best_inactive.dense_score >= 0.50
                    and best_inactive.score >= self.INACTIVE_MATCH_THRESHOLD
                    and (_parse_iso_date(best_inactive.expiry_date) is None or ref_date > _parse_iso_date(best_inactive.expiry_date))
                )
                else []
            )
            reason = "OBSOLETE_SOURCE_ONLY" if obsolete_fallback else "INSUFFICIENT_EVIDENCE"
            notice = (
                f"No active Horizon Sandbox Bank policy covers '{ungrounded_entity}'."
                if ungrounded_entity is not None
                else None
            )
            return RetrievalResult(
                query=query,
                chunks=[],
                obsolete_chunks=obsolete_fallback,
                abstain=True,
                abstain_reason=reason,
                superseded_notice=notice,
                conflict_detected=False,
                is_comparison=is_comparison,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=ref_date_str,
            )

        # 5. Select final chunks with per-chunk relevance floor to strip noisy tail chunks
        effective_k = max(top_k, len(compared_products) * 2, 6) if is_comparison else top_k
        min_tail_score = max(self.CHUNK_SCORE_FLOOR, best_active.score - 0.28)
        selected: list[RetrievedChunk] = [best_active]
        for cand in active_candidates[1:]:
            if len(selected) >= effective_k:
                break
            if is_comparison and cand.product_name in compared_products:
                if cand.score >= 0.30:
                    selected.append(cand)
            elif cand.score >= min_tail_score:
                selected.append(cand)

        selected_doc_ids = {c.document_id for c in selected}

        # 6. Multi-hop supersession & independent upcoming-schedule notice generation
        notice_parts: list[str] = []
        relevant_superseded: list[RetrievedChunk] = []

        if is_historical_or_future and ref_date < today:
            top_hist = selected[0]
            end_verb = "expired" if top_hist.validity_status == "EXPIRED" else "superseded"
            notice_parts.append(
                f"Historical point-in-time policy as of {ref_date_str}: "
                f"{top_hist.document_id} v{top_hist.version} (effective {top_hist.effective_date}"
                f"{', ' + end_verb + ' ' + top_hist.expiry_date if top_hist.expiry_date else ''})."
            )
        elif is_historical_or_future and ref_date > today:
            top_fut = selected[0]
            notice_parts.append(
                f"Scheduled future policy as of {ref_date_str}: "
                f"{top_fut.document_id} v{top_fut.version} (effective {top_fut.effective_date}, "
                f"status {top_fut.validity_status})."
            )
        else:
            for old in superseded_chunks:
                terminal = self._resolve_terminal_replacement(old.document_id)
                if terminal in selected_doc_ids and old.score >= 0.35:
                    relevant_superseded.append(old)
            if relevant_superseded:
                old = relevant_superseded[0]
                terminal = self._resolve_terminal_replacement(old.document_id)
                replacement = next((c for c in selected if c.document_id == terminal), selected[0])
                notice_parts.append(
                    f"Active policy {replacement.document_id} v{replacement.version} "
                    f"(effective {replacement.effective_date}) supersedes obsolete "
                    f"{old.document_id} v{old.version} (effective {old.effective_date})."
                )
            # Only surface UPCOMING notices for policies whose effective_date is STILL strictly in the future (> today)
            if upcoming_chunks:
                top_prod = selected[0].product_name
                matching_upcoming = [
                    u
                    for u in upcoming_chunks
                    if u.product_name == top_prod
                    and u.score >= 0.40
                    and (_parse_iso_date(u.effective_date) is not None and _parse_iso_date(u.effective_date) > today)
                ]
                if matching_upcoming:
                    u = matching_upcoming[0]
                    notice_parts.append(
                        f"Note: Scheduled future update {u.document_id} v{u.version} takes effect on "
                        f"{u.effective_date} (not yet active as of {today.strftime('%Y-%m-%d')})."
                    )

        superseded_notice = " ".join(notice_parts) if notice_parts else None

        return RetrievalResult(
            query=query,
            chunks=selected,
            obsolete_chunks=relevant_superseded[:2],
            abstain=False,
            abstain_reason=None,
            superseded_notice=superseded_notice,
            conflict_detected=False,
            is_comparison=is_comparison,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            as_of_date=ref_date_str,
        )
