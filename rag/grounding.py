"""Corpus-driven out-of-corpus entity grounding and active numeric conflict detection for RAG."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from rag.bm25 import BANKING_SYNONYMS, STOPWORDS, stem_token, tokenize_text

_MONETARY_OR_RATE_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?%")
_TIME_12H_RE = re.compile(r"(?<![:\d])\b(1[0-2]|0?[1-9]):([0-5]\d)\s*(AM|PM)\b", re.IGNORECASE)
_DURATION_CONFLICT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:-|\s+)(?:(business|working|calendar)\s*[- ]?)?"
    r"(days?|months?|years?|hours?|weeks?)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[A-Za-z0-9]+")

# Universal banking product head nouns & conversational glue words for corpus-driven OOC grounding
_BANKING_HEAD_NOUNS: frozenset[str] = frozenset(
    {
        "account", "accounts", "card", "cards", "loan", "loans", "deposit", "deposits",
        "insurance", "mortgage", "mortgages", "check", "checks", "cheque", "cheques",
        "checking", "savings", "cd", "cds", "fd", "fds", "transfer", "transfers",
        "wire", "wires", "credit", "debit", "trading", "brokerage", "investment",
        "investments", "fund", "funds", "order", "orders", "equity", "wallet",
        "banking", "financing", "refinancing", "overdraft", "overdrafts", "custody",
        "plan", "plans", "lease", "leasing", "stock", "stocks", "staking", "options",
        "futures", "etf", "etfs", "bonds",
    }
)
_ATTRIBUTE_HEAD_NOUNS: frozenset[str] = frozenset(
    {"fee", "fees", "rate", "rates", "limit", "limits", "penalty", "penalties", "charge", "charges"}
)
_GENERIC_MODIFIERS: frozenset[str] = STOPWORDS | frozenset(
    {
        "all", "any", "some", "each", "every", "other", "another", "no", "new", "old",
        "active", "previous", "past", "future", "upcoming", "next", "latest", "scheduled",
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
        "fraudulent", "unauthorized", "unrecognized", "disputed", "suspicious",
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
_TRAVEL_QUERY_HINTS: frozenset[str] = frozenset(
    {"travel", "travelling", "traveling", "abroad", "overseas", "visiting", "trip", "vacation"}
)
_ISO_COUNTRY_NAMES: frozenset[str] = frozenset(
    {
        "france", "germany", "japan", "singapore", "india", "canada", "australia", "switzerland",
        "italy", "spain", "mexico", "brazil", "china", "korea", "netherlands", "ireland",
        "britain", "england", "scotland", "wales", "uae", "dubai", "thailand", "vietnam",
        "malaysia", "indonesia", "philippines", "sweden", "norway", "denmark", "belgium",
        "austria", "portugal", "greece", "poland", "turkey", "qatar", "saudi", "oman",
        "kuwait", "bahrain", "israel", "egypt", "kenya", "nigeria", "africa", "europe",
        "asia", "america", "zealand", "hong", "taiwan",
    }
)
_USER_ACTION_FEATURE_RE = re.compile(
    r"(?i)\b(?:(?:can|could|may|do|does|will|would)\s+(?:i|we|you|one|customers?|horizon(?:\s+bank)?)\s+|to\s+)"
    r"(?:use|deposit|withdraw|buy|sell|trade|link|connect|send|transfer|pay\s+with|pay\s+via|receive|hold|stake)\s+"
    r"(?:a\s+|an\s+|the\s+)?([a-z0-9][a-z0-9'-]{2,})\b"
)
_RELATIONSHIP_MARKERS: frozenset[str] = frozenset(
    {"wife", "husband", "spouse", "partner", "son", "daughter", "mother", "father", "friend", "named", "called"}
)
_HOLIDAY_HINTS: frozenset[str] = frozenset({"holiday", "holidays", "branch", "hours", "closed"})
_UNGROUNDED_ACTION_NOUNS: frozenset[str] = frozenset({"stocks", "stock", "staking", "options", "futures", "etf", "etfs"})
_DISPUTE_QUERY_HINTS: frozenset[str] = frozenset(
    {"dispute", "disputed", "chargeback", "unauthorized", "fraudulent", "unrecognized", "fraud", "scam"}
)
_DISPUTE_CORPUS_HINTS: frozenset[str] = frozenset({"dispute", "chargeback", "unauthorized", "billing"})
_DISPUTE_MERCHANT_FOLLOWERS: frozenset[str] = frozenset(
    {"charge", "charges", "purchase", "purchases", "transaction", "transactions", "debit", "payment", "bill"}
)
_DOC_ID_TOKEN_RE = re.compile(r"^(?:POL|PROD|FAQ)-[A-Z0-9-]+$")
_CONFLICT_GENERIC_TOKENS: frozenset[str] = frozenset(
    {
        "fee", "rate", "limit", "card", "account", "loan", "bank", "horizon",
        "customer", "annual", "monthly", "daily", "per", "day", "year", "month",
        "usd", "standard", "minimum", "maximum", "apy", "apr", "amount", "charge",
    }
)


def _token_variants(word: str) -> set[str]:
    """Return a token plus its stem and configured general banking synonym variants."""
    low = word.lower().strip()
    if not low:
        return set()
    stemmed = stem_token(low)
    variants: set[str] = {low, stemmed} if stemmed else {low}
    for key in (low, stemmed):
        syns = BANKING_SYNONYMS.get(key)
        if syns:
            for syn in syns:
                variants.add(syn.lower())
                variants.add(stem_token(syn.lower()))
    return variants


def _is_in_vocab(word: str, effective_vocab: set[str]) -> bool:
    """Return True if `word`, its stem/synonyms, or singular form exists in `effective_vocab`."""
    variants = _token_variants(word)
    if variants & effective_vocab:
        return True
    low_w = word.lower()
    if len(low_w) >= 4 and low_w.endswith("s") and low_w[:-1] in effective_vocab:
        return True
    return False


def _is_pair_grounded(
    mod_word: str,
    head_word: str,
    *,
    effective_vocab: set[str],
    alias_vocab: set[str] | None,
    cleaned_chunks: list[str],
    segment_tokens: set[str],
    top_chunks: list[Any],
    top_ce: float | None,
    top_prod_tokens: set[str],
    extra_heads: tuple[str, ...] = (),
) -> bool:
    """Return True if a `<modifier> <banking_head>` pair is grounded in retrieved or eligible corpus text."""
    mod_vars = _token_variants(mod_word)
    head_vars = _token_variants(head_word)
    for eh in extra_heads:
        head_vars |= _token_variants(eh)
    if not (mod_vars & effective_vocab):
        return False

    # Known alias modifier (e.g. "fdic" -> Deposit Insurance Policy): grounded if head is in top product
    if alias_vocab and (mod_vars & alias_vocab) and (head_vars & top_prod_tokens):
        return True

    # Customer segment + banking product noun is valid if both appear in the same eligible chunk
    if mod_vars & segment_tokens:
        for chunk_txt in cleaned_chunks:
            chunk_words = set(_WORD_RE.findall(chunk_txt))
            all_w = chunk_words | {stem_token(w) for w in chunk_words}
            if (mod_vars & all_w) and (head_vars & all_w):
                return True

    # Strong CrossEncoder match where head is literally the retrieved product AND modifier appears in top chunk
    # (fixes "replacement debit card", "travel credit card", "home purchase loan" without relaxing OOC products!)
    if top_chunks and top_ce is not None and top_ce >= 1.0 and (head_vars & top_prod_tokens):
        for chunk_txt in cleaned_chunks[:2]:
            chunk_words = set(_WORD_RE.findall(chunk_txt))
            all_w = chunk_words | {stem_token(w) for w in chunk_words}
            if mod_vars & all_w:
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


def _check_modifier_head_pairs(
    cleaned_query: str,
    *,
    effective_vocab: set[str],
    alias_vocab: set[str] | None,
    cleaned_chunks: list[str],
    segment_tokens: set[str],
    top_chunks: list[Any],
    top_ce: float | None,
    top_prod_tokens: set[str],
    is_dispute_query: bool,
) -> str | None:
    """Step 1: Validate `<modifier> <banking_head_noun>` phrases within contiguous clause boundaries."""
    clauses = re.split(r"[,;?!.]+", cleaned_query)
    for clause in clauses:
        clause_words = [w.lower() for w in _WORD_RE.findall(clause)]
        for idx in range(1, len(clause_words)):
            head = clause_words[idx]
            mod = clause_words[idx - 1]
            if mod in _GENERIC_MODIFIERS or mod.isdigit() or len(mod) <= 1:
                continue
            if head in _ATTRIBUTE_HEAD_NOUNS:
                # Skip example merchant names in transaction dispute queries ("dispute a fraudulent Netflix charge")
                if is_dispute_query and head in _DISPUTE_MERCHANT_FOLLOWERS:
                    continue
                if not _is_in_vocab(mod, effective_vocab):
                    return f"{mod} {head}"
                continue
            if head not in _BANKING_HEAD_NOUNS:
                continue
            if mod == "business" and idx + 1 < len(clause_words) and clause_words[idx + 1] in {"day", "days"}:
                continue
            # For compound heads like "replacement debit card" or "travel credit card", allow grounding on "card" too
            extra_heads: tuple[str, ...] = ()
            if head in {"debit", "credit"} and idx + 1 < len(clause_words) and clause_words[idx + 1] in {"card", "cards"}:
                extra_heads = (clause_words[idx + 1],)
            if not _is_pair_grounded(
                mod,
                head,
                effective_vocab=effective_vocab,
                alias_vocab=alias_vocab,
                cleaned_chunks=cleaned_chunks,
                segment_tokens=segment_tokens,
                top_chunks=top_chunks,
                top_ce=top_ce,
                top_prod_tokens=top_prod_tokens,
                extra_heads=extra_heads,
            ):
                return f"{mod} {head}"
    return None


def _check_unindexed_proper_nouns(
    query: str,
    *,
    q_word_set: set[str],
    effective_vocab: set[str],
    segment_tokens: set[str],
    top_supports_holidays: bool,
    top_supports_international: bool,
    top_ce: float | None,
    top_dense: float,
    is_dispute_query: bool,
) -> str | None:
    """Step 2: Flag unindexed external proper nouns & ALL-CAPS acronyms while preserving travel/country & dispute terms."""
    sentences = re.split(r"[.!?]+\s+", query.strip())
    for sent in sentences:
        raw_tokens = re.findall(r"[A-Za-z][A-Za-z0-9'-]*", sent)
        for pos, raw_tok in enumerate(raw_tokens):
            tok = raw_tok[:-2] if raw_tok.lower().endswith("'s") else raw_tok
            if len(tok) <= 1 or _DOC_ID_TOKEN_RE.match(tok):
                continue
            low = tok.lower()
            if low in _ENTITY_SKIP_WORDS or low in _GENERIC_MODIFIERS or low in segment_tokens or low.startswith("i'"):
                continue
            if pos >= 2 and raw_tokens[pos - 2].lower() in {"i", "name"} and raw_tokens[pos - 1].lower() in {"am", "is"}:
                continue
            prev_word = raw_tokens[pos - 1].lower() if pos > 0 else ""
            # Skip family/relationship references ("My wife Sarah", "my spouse Alex")
            if prev_word in _RELATIONSHIP_MARKERS:
                continue
            # Skip holiday names when retrieved docs explicitly cover holiday hours
            if top_supports_holidays and (
                low in _HOLIDAY_HINTS
                or (
                    prev_word in {"on", "during", "for"}
                    and bool({"open", "closed", "hours", "branch", "branches", "holiday", "holidays"} & q_word_set)
                )
            ):
                continue
            # Preserve travel destination queries and sovereign wire country names while rejecting non-countries
            in_loc_context = prev_word in _LOCATION_PREPOSITIONS or (
                (prev_word in {"or", "and"} or re.search(rf",\s*{re.escape(tok)}\b", sent) is not None)
                and any(
                    pos - off >= 0 and raw_tokens[pos - off].lower() in _LOCATION_PREPOSITIONS
                    for off in range(2, 5)
                )
            )
            is_travel_loc = (
                bool(q_word_set & _TRAVEL_QUERY_HINTS)
                and top_supports_international
                and (top_ce is None or top_ce >= -2.5 or top_dense >= 0.42)
            )
            is_wire_country = (
                bool({"wire", "swift"} & q_word_set)
                and low in _ISO_COUNTRY_NAMES
                and (top_ce is None or top_ce >= -2.5 or top_dense >= 0.42)
            )
            if in_loc_context and (is_travel_loc or is_wire_country):
                continue
            # Preserve example merchant names inside unauthorized/fraudulent charge dispute queries
            if is_dispute_query and any(
                pos + off < len(raw_tokens) and raw_tokens[pos + off].lower() in _DISPUTE_MERCHANT_FOLLOWERS
                for off in range(1, 4)
            ):
                continue
            is_all_caps_acronym = tok.isupper() and len(tok) >= 2 and tok.isalpha()
            is_mid_sentence_proper = pos > 0 and tok[0].isupper() and any(ch.islower() for ch in tok[1:])
            if (is_all_caps_acronym or is_mid_sentence_proper) and not _is_in_vocab(low, effective_vocab):
                return tok
    return None


def _check_feature_inquiries(
    query: str,
    *,
    effective_vocab: set[str],
    segment_tokens: set[str],
) -> str | None:
    """Step 3: Catch unindexed lowercase feature and fintech/crypto user-action inquiries."""
    for pattern in (_FEATURE_INQUIRY_RE, _USER_ACTION_FEATURE_RE):
        for m in pattern.finditer(query):
            candidate = m.group(1).strip("'").lower()
            if candidate.endswith("'s"):
                candidate = candidate[:-2]
            if candidate.endswith("ing") and candidate not in {"checking", "trading", "leasing", "banking"}:
                continue
            stem = stem_token(candidate)
            has_stem_prefix = len(stem) >= 5 and any(v.startswith(stem) for v in effective_vocab)
            # Support hyphenated compound terms like "auto-renewal" when every non-generic sub-part matches corpus stems
            hyphen_grounded = False
            if "-" in candidate:
                sub_parts = [p for p in candidate.split("-") if len(p) >= 2 and p not in _GENERIC_MODIFIERS]
                if sub_parts and all(
                    _is_in_vocab(p, effective_vocab)
                    or (len(stem_token(p)) >= 4 and any(v.startswith(stem_token(p)) for v in effective_vocab))
                    for p in sub_parts
                ):
                    hyphen_grounded = True
            if (
                len(candidate) >= 3
                and not candidate.isdigit()
                and candidate not in _GENERIC_MODIFIERS
                and candidate not in _ENTITY_SKIP_WORDS
                and candidate not in segment_tokens
                and not _is_in_vocab(candidate, effective_vocab)
                and not has_stem_prefix
                and not hyphen_grounded
            ):
                return candidate
    return None


def check_corpus_entity_grounding(
    query: str,
    top_chunks: list[Any],
    corpus_vocab: set[str],
    *,
    corpus_chunk_texts: list[str] | None = None,
    corpus_segments: set[str] | None = None,
    alias_vocab: set[str] | None = None,
) -> str | None:
    """Data-driven out-of-corpus guard built directly from the indexed corpus vocabulary.

    Returns the ungrounded entity or product phrase if the query explicitly asks about an
    external institution, unsupported service, or unindexed `<modifier> <banking_noun>` product
    that does not exist in the eligible corpus; otherwise returns None.
    """
    if not corpus_vocab:
        return None

    effective_vocab = corpus_vocab | (alias_vocab or set())
    raw_texts = (
        [f"{c.product_name} {c.section} {c.segment} {c.text}" for c in top_chunks[:4]]
        if top_chunks
        else (corpus_chunk_texts or [])
    )
    cleaned_chunks = []
    for txt in raw_texts:
        cleaned = re.sub(r"\bbusiness\s+(?:days?|hours?)\b", "", txt.lower())
        # Strip explicit negative eligibility/inclusion statements so they cannot ground OOC products
        cleaned = re.sub(r"(?i)\bnot\s+(?:eligible|available)\s+for\s+[^.\n;]+", "", cleaned)
        cleaned = re.sub(
            r"(?i)\b(?:does|do)\s+not\s+(?:offer|support|allow|provide|include|permit)\s+[^.\n;]+",
            "",
            cleaned,
        )
        cleaned_chunks.append(cleaned)
    segment_tokens = corpus_segments or {"retail", "premier", "wealth", "senior", "nri", "corporate", "salary"}

    top_chunk_words = set(_WORD_RE.findall(cleaned_chunks[0])) if cleaned_chunks else set()
    top_supports_international = bool(top_chunk_words & _INTERNATIONAL_CORPUS_HINTS)
    top_supports_holidays = bool(top_chunk_words & _HOLIDAY_HINTS)
    top_supports_dispute = bool(top_chunk_words & _DISPUTE_CORPUS_HINTS)
    top_ce = top_chunks[0].rerank_score if top_chunks else None
    top_dense = top_chunks[0].dense_score if top_chunks else 0.0
    top_prod_tokens = (
        set(_WORD_RE.findall(str(top_chunks[0].product_name).lower()))
        | {stem_token(w) for w in _WORD_RE.findall(str(top_chunks[0].product_name).lower())}
        if top_chunks
        else set()
    )

    cleaned_query = re.sub(r"'s\b", "", query)
    q_words = [w.lower() for w in _WORD_RE.findall(cleaned_query)]
    q_word_set = set(q_words)
    # Debit cards do not have a revolving credit APR
    if "debit" in q_word_set and "credit" not in q_word_set and "apr" in q_word_set:
        if not any("apr" in set(_WORD_RE.findall(c)) for c in cleaned_chunks[:2]):
            return "debit card APR"
    is_deposit_insurance_query = (
        bool({"insurance", "insured", "fdic"} & q_word_set)
        and ("insurance" in top_prod_tokens or "deposit" in top_prod_tokens)
        and (top_ce is None or top_ce >= 2.0)
    )
    if not is_deposit_insurance_query:
        for act in sorted(_UNGROUNDED_ACTION_NOUNS):
            if act in q_word_set and act not in effective_vocab and stem_token(act) not in effective_vocab:
                return act
    is_dispute_query = bool(q_word_set & _DISPUTE_QUERY_HINTS) and top_supports_dispute and (
        top_ce is None or top_ce >= -1.0
    )

    step1 = _check_modifier_head_pairs(
        cleaned_query,
        effective_vocab=effective_vocab,
        alias_vocab=alias_vocab,
        cleaned_chunks=cleaned_chunks,
        segment_tokens=segment_tokens,
        top_chunks=top_chunks,
        top_ce=top_ce,
        top_prod_tokens=top_prod_tokens,
        is_dispute_query=is_dispute_query,
    )
    if step1 is not None:
        return step1

    step2 = _check_unindexed_proper_nouns(
        query,
        q_word_set=q_word_set,
        effective_vocab=effective_vocab,
        segment_tokens=segment_tokens,
        top_supports_holidays=top_supports_holidays,
        top_supports_international=top_supports_international,
        top_ce=top_ce,
        top_dense=top_dense,
        is_dispute_query=is_dispute_query,
    )
    if step2 is not None:
        return step2

    return _check_feature_inquiries(
        query,
        effective_vocab=effective_vocab,
        segment_tokens=segment_tokens,
    )


def _parse_normalized_metric(raw: str) -> tuple[str, Decimal] | None:
    """Normalize a `$` amount or `%` rate string into a comparable `(unit, Decimal)` tuple."""
    cleaned = raw.strip().replace(",", "")
    if cleaned.startswith("$"):
        unit = "$"
        num_str = cleaned[1:]
    elif cleaned.endswith("%"):
        unit = "%"
        num_str = cleaned[:-1]
    else:
        return None
    try:
        return unit, Decimal(num_str).normalize()
    except InvalidOperation:
        return None


def _extract_clause_metrics(clause: str) -> list[tuple[str, Decimal]]:
    """Extract normalized `$`, `%`, 12-hour `time`, and typed `dur:...` metrics from one clause."""
    metrics: list[tuple[str, Decimal]] = []
    for raw_v in _MONETARY_OR_RATE_RE.findall(clause):
        parsed = _parse_normalized_metric(raw_v)
        if parsed is not None:
            metrics.append(parsed)
    for m in _TIME_12H_RE.finditer(clause):
        hour = int(m.group(1))
        minute = int(m.group(2))
        is_pm = m.group(3).upper() == "PM"
        h24 = (hour % 12) + (12 if is_pm else 0)
        minutes_since_midnight = Decimal(h24 * 60 + minute)
        metrics.append(("time", minutes_since_midnight))
    for m in _DURATION_CONFLICT_RE.finditer(clause):
        num_s = m.group(1)
        qual = (m.group(2) or "").lower()
        if qual == "working":
            qual = "business"
        unit = m.group(3).lower().rstrip("s")
        unit_key = f"dur:{qual}_{unit}" if qual else f"dur:{unit}"
        try:
            metrics.append((unit_key, Decimal(num_s).normalize()))
        except InvalidOperation:
            continue
    return metrics


def detect_active_numeric_conflicts(
    chunks: list[Any],
    query: str,
    *,
    is_comparison: bool = False,
) -> tuple[bool, str | None]:
    """Detect incompatible `$`, `%`, 12-hour `time`, or `dur:...` figures across distinct ACTIVE documents.

    Normalizes numeric formatting (`$20.00 == $20`, `2.50% == 2.5%`, `4:00 PM` vs `5:00 PM`), compares
    strictly within the same unit class, and inspects all document pairs `(i, j)`.
    """
    if len(chunks) < 2 or is_comparison:
        return False, None

    q_terms = set(tokenize_text(query, expand_synonyms=False))
    q_specific = q_terms - _CONFLICT_GENERIC_TOKENS

    tier_words = {"classic", "gold", "platinum", "premier", "retail", "senior", "nri", "salary"}
    conflict_generic_tokens = frozenset({
        "horizon", "bank", "sandbox", "policy", "document", "section", "active", "effective",
        "account", "accounts", "card", "cards", "tier", "tiers", "standard", "basic",
        "per", "up", "to", "for", "of", "the", "a", "an", "and", "or",
        "is", "are", "be", "in", "on", "at", "by", "from", "with",
        "usd", "aed", "eur", "gbp", "percent",
        "day", "days", "month", "months", "year", "years", "hour", "hours", "week", "weeks",
        "business", "working", "calendar", "am", "pm", "est", "cst", "pst", "utc",
    })

    def _comparable_values(vals: set[Decimal]) -> set[Decimal]:
        non_zero = {v for v in vals if v != Decimal("0")}
        return non_zero if non_zero else vals

    def _topics_match(topic_a: frozenset[str], topic_b: frozenset[str]) -> bool:
        if not topic_a or not topic_b:
            return False
        return topic_a == topic_b or len(topic_a & topic_b) >= 2

    # Pass 1: Same product_name across >=2 distinct ACTIVE documents (all pairs, topic- & unit-separated)
    by_product: dict[str, list[Any]] = {}
    for chunk in chunks:
        if chunk.validity_status == "ACTIVE" and chunk.score >= 0.48:
            by_product.setdefault(chunk.product_name.lower(), []).append(chunk)

    for _prod, prod_chunks in by_product.items():
        if len({c.document_id for c in prod_chunks}) < 2:
            continue
        metric_by_doc_topic_unit: dict[tuple[str, frozenset[str], str], set[Decimal]] = {}
        for chunk in prod_chunks:
            header_terms = set(tokenize_text(f"{chunk.product_name} {chunk.section}", expand_synonyms=False))
            for line in chunk.text.splitlines():
                for clause in re.split(r"(?<=[.;])\s+", line):
                    line_terms = set(tokenize_text(clause, expand_synonyms=False))
                    if not (line_terms & q_terms):
                        continue
                    metrics = _extract_clause_metrics(clause)
                    if not metrics:
                        continue
                    line_topic = frozenset((line_terms - conflict_generic_tokens) - tier_words)
                    if not line_topic:
                        line_topic = frozenset((header_terms - conflict_generic_tokens) - tier_words)
                    for unit, dec_val in metrics:
                        metric_by_doc_topic_unit.setdefault(
                            (chunk.document_id, line_topic, unit), set()
                        ).add(dec_val)

        items = list(metric_by_doc_topic_unit.items())
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (doc_a, topic_a, unit_a), vals_a = items[i]
                (doc_b, topic_b, unit_b), vals_b = items[j]
                if doc_a == doc_b or unit_a != unit_b:
                    continue
                if _topics_match(topic_a, topic_b) and _comparable_values(vals_a).isdisjoint(
                    _comparable_values(vals_b)
                ):
                    doc_list = ", ".join(sorted([doc_a, doc_b]))
                    return (
                        True,
                        f"Active documents ({doc_list}) report conflicting figures for this policy topic.",
                    )

    # Pass 2: Cross-document same-product-family metric conflict scoped by (tier, line_topic, unit)
    generic_prod_words = {
        "horizon", "sandbox", "bank", "everyday", "premier", "rewards", "account", "accounts",
        "loan", "loans", "card", "cards", "policy", "guide", "brochure", "handbook", "scheme",
        "credit", "tier", "tiers", "special", "standard", "banking", "customer", "retail",
    }
    if len(q_specific) >= 2:
        by_category: dict[str, list[Any]] = {}
        for chunk in chunks:
            if chunk.validity_status == "ACTIVE" and chunk.score >= 0.52:
                by_category.setdefault(chunk.product_category.lower(), []).append(chunk)

        for _cat, cat_chunks in by_category.items():
            if len({c.document_id for c in cat_chunks}) < 2:
                continue
            metric_by_doc_tier_topic_unit: dict[
                tuple[str, frozenset[str], frozenset[str], str],
                tuple[set[str], set[Decimal]],
            ] = {}
            for chunk in cat_chunks:
                prod_family = {
                    stem_token(w)
                    for w in _WORD_RE.findall(chunk.product_name.lower())
                    if w not in generic_prod_words and len(w) > 2
                }
                section_terms = set(tokenize_text(chunk.section, expand_synonyms=False))
                header_terms = set(tokenize_text(f"{chunk.product_name} {chunk.section}", expand_synonyms=False))
                header_tiers = frozenset(section_terms & tier_words) or frozenset(header_terms & tier_words)
                for line in chunk.text.splitlines():
                    for clause in re.split(r"(?<=[.;])\s+", line):
                        line_terms = set(tokenize_text(clause, expand_synonyms=False))
                        matched_specific = (line_terms | header_terms) & q_specific
                        if len(matched_specific) >= 2 and (line_terms & q_specific):
                            metrics = _extract_clause_metrics(clause)
                            if not metrics:
                                continue
                            line_tiers = frozenset(line_terms & tier_words) or header_tiers
                            line_topic = frozenset((line_terms - conflict_generic_tokens) - tier_words)
                            if not line_topic:
                                line_topic = frozenset((header_terms - conflict_generic_tokens) - tier_words)
                            for unit, dec_val in metrics:
                                key = (chunk.document_id, line_tiers, line_topic, unit)
                                entry = metric_by_doc_tier_topic_unit.setdefault(key, (prod_family, set()))
                                entry[1].add(dec_val)

            items2 = list(metric_by_doc_tier_topic_unit.items())
            for i in range(len(items2)):
                for j in range(i + 1, len(items2)):
                    (doc_a, tiers_a, topic_a, unit_a), (fam_a, vals_a) = items2[i]
                    (doc_b, tiers_b, topic_b, unit_b), (fam_b, vals_b) = items2[j]
                    if doc_a == doc_b or tiers_a != tiers_b or unit_a != unit_b:
                        continue
                    if (
                        (fam_a & fam_b)
                        and _topics_match(topic_a, topic_b)
                        and _comparable_values(vals_a).isdisjoint(_comparable_values(vals_b))
                    ):
                        doc_list = ", ".join(sorted([doc_a, doc_b]))
                        return (
                            True,
                            f"Active documents ({doc_list}) report conflicting figures for this policy metric.",
                        )

    return False, None
