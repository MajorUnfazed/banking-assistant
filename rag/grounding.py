"""Corpus-driven out-of-corpus entity grounding and active numeric conflict detection for RAG."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from rag.bm25 import BANKING_SYNONYMS, STOPWORDS, stem_token, tokenize_text

_MONETARY_OR_RATE_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?%")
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
    cleaned_chunks = [re.sub(r"\bbusiness\s+days?\b", "", txt.lower()) for txt in raw_texts]
    segment_tokens = corpus_segments or {"retail", "premier", "wealth", "senior", "nri", "corporate", "salary"}

    def _in_vocab(word: str) -> bool:
        variants = _token_variants(word)
        if variants & effective_vocab:
            return True
        low_w = word.lower()
        if len(low_w) >= 4 and low_w.endswith("s") and low_w[:-1] in effective_vocab:
            return True
        return False

    top_chunk_words = set(_WORD_RE.findall(cleaned_chunks[0])) if cleaned_chunks else set()
    top_supports_international = bool(top_chunk_words & _INTERNATIONAL_CORPUS_HINTS)
    top_supports_dispute = bool(top_chunk_words & _DISPUTE_CORPUS_HINTS)
    top_ce = top_chunks[0].rerank_score if top_chunks else None
    top_prod_tokens = (
        set(_WORD_RE.findall(str(top_chunks[0].product_name).lower()))
        | {stem_token(w) for w in _WORD_RE.findall(str(top_chunks[0].product_name).lower())}
        if top_chunks
        else set()
    )

    cleaned_query = re.sub(r"'s\b", "", query)
    q_words = [w.lower() for w in _WORD_RE.findall(cleaned_query)]
    is_dispute_query = bool(set(q_words) & _DISPUTE_QUERY_HINTS) and top_supports_dispute and (
        top_ce is None or top_ce >= -1.0
    )

    def _pair_grounded(mod_word: str, head_word: str, *, extra_heads: tuple[str, ...] = ()) -> bool:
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

    # 1. Check `<modifier> <banking_head_noun>` product phrases
    for idx in range(1, len(q_words)):
        head = q_words[idx]
        mod = q_words[idx - 1]
        if mod in _GENERIC_MODIFIERS or mod.isdigit() or len(mod) <= 1:
            continue
        if head in _ATTRIBUTE_HEAD_NOUNS:
            # Skip example merchant names in transaction dispute queries ("dispute a fraudulent Netflix charge")
            if is_dispute_query and head in _DISPUTE_MERCHANT_FOLLOWERS:
                continue
            if not _in_vocab(mod):
                return f"{mod} {head}"
            continue
        if head not in _BANKING_HEAD_NOUNS:
            continue
        if mod == "business" and idx + 1 < len(q_words) and q_words[idx + 1] in {"day", "days"}:
            continue
        # For compound heads like "replacement debit card" or "travel credit card", allow grounding on "card" too
        extra_heads: tuple[str, ...] = ()
        if head in {"debit", "credit"} and idx + 1 < len(q_words) and q_words[idx + 1] in {"card", "cards"}:
            extra_heads = (q_words[idx + 1],)
        if not _pair_grounded(mod, head, extra_heads=extra_heads):
            return f"{mod} {head}"

    # 2. Check unindexed external proper nouns & ALL-CAPS acronyms (zero hardcoded competitor lists)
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
            next_word = raw_tokens[pos + 1].lower() if pos + 1 < len(raw_tokens) else ""
            # Preserve travel/abroad destination queries ("travelling to France", "debit card in Japan")
            if (
                (prev_word in _LOCATION_PREPOSITIONS or next_word in {"citizen", "citizens", "resident", "residents"})
                and top_supports_international
                and (top_ce is None or top_ce >= -2.5)
            ):
                continue
            # Preserve example merchant names inside unauthorized/fraudulent charge dispute queries ("Netflix charge", "Amazon purchase")
            if is_dispute_query and next_word in _DISPUTE_MERCHANT_FOLLOWERS:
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
        if candidate.endswith("ing") and candidate not in {"checking", "trading", "leasing", "banking"}:
            continue
        stem = stem_token(candidate)
        has_stem_prefix = len(stem) >= 5 and any(v.startswith(stem) for v in effective_vocab)
        # Support hyphenated compound terms like "auto-renewal" when every non-generic sub-part matches corpus stems
        hyphen_grounded = False
        if "-" in candidate:
            sub_parts = [p for p in candidate.split("-") if len(p) >= 2 and p not in _GENERIC_MODIFIERS]
            if sub_parts and all(
                _in_vocab(p)
                or (len(stem_token(p)) >= 4 and any(v.startswith(stem_token(p)) for v in effective_vocab))
                for p in sub_parts
            ):
                hyphen_grounded = True
        if (
            len(candidate) >= 3
            and candidate not in _GENERIC_MODIFIERS
            and candidate not in _ENTITY_SKIP_WORDS
            and candidate not in segment_tokens
            and not _in_vocab(candidate)
            and not has_stem_prefix
            and not hyphen_grounded
        ):
            return candidate

    return None


def _parse_normalized_metric(raw: str) -> tuple[Literal["$", "%"], Decimal] | None:
    """Normalize a `$` amount or `%` rate string into a comparable `(unit, Decimal)` tuple."""
    cleaned = raw.strip().replace(",", "")
    if cleaned.startswith("$"):
        unit: Literal["$", "%"] = "$"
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


def detect_active_numeric_conflicts(
    chunks: list[Any],
    query: str,
    *,
    is_comparison: bool = False,
) -> tuple[bool, str | None]:
    """Detect incompatible `$` fee/limit or `%` rate figures across distinct ACTIVE documents.

    Normalizes numeric formatting (`$20.00 == $20`, `2.50% == 2.5%`), compares `$` and `%` strictly
    within their own unit class, and inspects all document pairs `(i, j)` rather than only the first two.
    """
    if len(chunks) < 2 or is_comparison:
        return False, None

    q_terms = set(tokenize_text(query, expand_synonyms=False))
    q_specific = q_terms - _CONFLICT_GENERIC_TOKENS

    # Pass 1: Same product_name across >=2 distinct ACTIVE documents (all pairs, unit-separated)
    by_product: dict[str, list[Any]] = {}
    for chunk in chunks:
        if chunk.validity_status == "ACTIVE" and chunk.score >= 0.48:
            by_product.setdefault(chunk.product_name.lower(), []).append(chunk)

    for _prod, prod_chunks in by_product.items():
        if len({c.document_id for c in prod_chunks}) < 2:
            continue
        metric_by_doc_unit: dict[tuple[str, Literal["$", "%"]], set[Decimal]] = {}
        for chunk in prod_chunks:
            for line in chunk.text.splitlines():
                line_terms = set(tokenize_text(line, expand_synonyms=False))
                if not (line_terms & q_terms):
                    continue
                vals = _MONETARY_OR_RATE_RE.findall(line)
                if len(vals) == 1:
                    parsed = _parse_normalized_metric(vals[0])
                    if parsed is not None:
                        unit, dec_val = parsed
                        metric_by_doc_unit.setdefault((chunk.document_id, unit), set()).add(dec_val)

        items = list(metric_by_doc_unit.items())
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (doc_a, unit_a), vals_a = items[i]
                (doc_b, unit_b), vals_b = items[j]
                if doc_a == doc_b or unit_a != unit_b:
                    continue
                if vals_a and vals_b and vals_a.isdisjoint(vals_b):
                    doc_list = ", ".join(sorted([doc_a, doc_b]))
                    return (
                        True,
                        f"Active documents ({doc_list}) report conflicting figures for this policy topic.",
                    )

    # Pass 2: Cross-document same-product-family metric conflict scoped by (tier, unit)
    generic_prod_words = {
        "horizon", "sandbox", "bank", "everyday", "premier", "rewards", "account", "accounts",
        "loan", "loans", "card", "cards", "policy", "guide", "brochure", "handbook", "scheme",
        "credit", "tier", "tiers", "special", "standard", "banking", "customer", "retail",
    }
    tier_words = {"classic", "gold", "platinum", "premier", "retail", "senior", "nri", "salary"}
    if len(q_specific) >= 2:
        by_category: dict[str, list[Any]] = {}
        for chunk in chunks:
            if chunk.validity_status == "ACTIVE" and chunk.score >= 0.52:
                by_category.setdefault(chunk.product_category.lower(), []).append(chunk)

        for _cat, cat_chunks in by_category.items():
            if len({c.document_id for c in cat_chunks}) < 2:
                continue
            metric_by_doc_tier_unit: dict[
                tuple[str, frozenset[str], Literal["$", "%"]], tuple[set[str], set[Decimal]]
            ] = {}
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
                            parsed = _parse_normalized_metric(vals[0])
                            if parsed is not None:
                                unit, dec_val = parsed
                                line_tiers = frozenset(line_terms & tier_words) or header_tiers
                                key = (chunk.document_id, line_tiers, unit)
                                entry = metric_by_doc_tier_unit.setdefault(key, (prod_family, set()))
                                entry[1].add(dec_val)

            items2 = list(metric_by_doc_tier_unit.items())
            for i in range(len(items2)):
                for j in range(i + 1, len(items2)):
                    (doc_a, tiers_a, unit_a), (fam_a, vals_a) = items2[i]
                    (doc_b, tiers_b, unit_b), (fam_b, vals_b) = items2[j]
                    if doc_a == doc_b or tiers_a != tiers_b or unit_a != unit_b:
                        continue
                    if (fam_a & fam_b) and vals_a and vals_b and vals_a.isdisjoint(vals_b):
                        doc_list = ", ".join(sorted([doc_a, doc_b]))
                        return (
                            True,
                            f"Active documents ({doc_list}) report conflicting figures for this policy metric.",
                        )

    return False, None
