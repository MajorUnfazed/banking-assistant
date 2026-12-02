"""Pure-Python BM25Okapi inverted index with lightweight stemming and banking synonym expansion."""

import math
import re
from collections import Counter

# Pure grammatical stopwords — intentionally excludes core banking nouns
# (bank, account, policy, loan, card, fee, rate, transfer) so domain queries keep signal.
STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
        "could", "did", "do", "does", "for", "from", "get", "had", "has", "have",
        "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "of", "on",
        "or", "our", "please", "should", "tell", "than", "that", "the", "their",
        "them", "there", "these", "they", "this", "to", "us", "was", "we", "were",
        "what", "when", "where", "which", "who", "will", "with", "would", "you",
        "your", "about", "horizon", "sandbox",
    }
)

# Domain synonym expansions applied at query time for lexical recall
BANKING_SYNONYMS: dict[str, tuple[str, ...]] = {
    "cd": ("fixed", "deposit", "certificate", "term"),
    "cds": ("fixed", "deposit", "certificate", "term"),
    "fd": ("fixed", "deposit", "term"),
    "charge": ("dispute", "chargeback", "transaction"),
    "charges": ("dispute", "chargeback", "fee"),
    "dispute": ("chargeback", "unauthorized", "billing"),
    "inactive": ("dormant", "dormancy", "inactivity"),
    "unused": ("dormant", "dormancy", "inactivity"),
    "dormant": ("inactive", "dormancy", "inactivity"),
    "break": ("early", "withdrawal", "premature", "penalty"),
    "premature": ("early", "withdrawal", "penalty"),
    "elderly": ("senior", "citizen"),
    "retired": ("senior", "citizen"),
    "65": ("senior", "citizen"),
    "60": ("senior", "citizen"),
    "car": ("auto", "vehicle"),
    "vehicle": ("auto", "car"),
    "mortgage": ("home", "loan"),
    "checking": ("current", "account"),
    "wire": ("transfer", "swift"),
    "swift": ("wire", "international", "remittance"),
    "atm": ("withdrawal", "cash"),
    "wheelchair": ("accessibility", "assisted", "disability"),
    "braille": ("accessibility", "assisted", "visual"),
    "disabled": ("accessibility", "assisted", "impairment"),
    "cryptocurrency": ("crypto", "digital", "asset", "custody"),
    "crypto": ("digital", "asset", "custody"),
    "vault": ("safe", "deposit", "locker"),
    "salary": ("corporate", "payroll"),
    "overseas": ("international", "nri", "foreign"),
    "forex": ("foreign", "currency", "exchange"),
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def stem_token(token: str) -> str:
    """Apply conservative English suffix normalization while preserving banking acronyms."""
    if len(token) <= 4 or token.isdigit():
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    if token.endswith("ing") and len(token) > 6:
        return token[:-3]
    if token.endswith("ed") and len(token) > 5:
        return token[:-2]
    if token.endswith("es") and len(token) > 5 and token[-3] in "sxzho":
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss") and len(token) > 4:
        return token[:-1]
    return token


def tokenize_text(text: str, *, expand_synonyms: bool = False) -> list[str]:
    """Tokenize and normalize text into BM25 terms with optional banking synonym expansion."""
    raw_tokens = _TOKEN_RE.findall(text.lower())
    out: list[str] = []
    for tok in raw_tokens:
        if len(tok) <= 1 or tok in STOPWORDS:
            continue
        stemmed = stem_token(tok)
        out.append(stemmed)
        if expand_synonyms:
            expansions = BANKING_SYNONYMS.get(tok) or BANKING_SYNONYMS.get(stemmed)
            if expansions:
                for syn in expansions:
                    out.append(stem_token(syn))
    return out


class BM25Index:
    """Okapi BM25 inverted index over chunk documents."""

    def __init__(
        self,
        doc_ids: list[str],
        documents: list[str],
        *,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self._doc_ids = list(doc_ids)
        self._k1 = k1
        self._b = b
        self._doc_count = len(doc_ids)
        self._doc_freqs: list[Counter[str]] = []
        self._doc_lengths: list[int] = []
        df: Counter[str] = Counter()

        for doc in documents:
            tokens = tokenize_text(doc, expand_synonyms=False)
            tf = Counter(tokens)
            self._doc_freqs.append(tf)
            self._doc_lengths.append(len(tokens))
            for term in tf:
                df[term] += 1

        self._avgdl = (sum(self._doc_lengths) / self._doc_count) if self._doc_count > 0 else 1.0
        self._idf: dict[str, float] = {
            term: math.log(1.0 + (self._doc_count - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def score_query_with_coverage(
        self,
        query: str,
        *,
        top_k: int = 25,
        allowed_ids: set[str] | None = None,
    ) -> list[tuple[str, float, float]]:
        """Return `(doc_id, bm25_score, query_term_coverage)` sorted descending by BM25 score."""
        if self._doc_count == 0:
            return []
        raw_base_terms = list(dict.fromkeys(tokenize_text(query, expand_synonyms=False)))
        q_terms = tokenize_text(query, expand_synonyms=True)
        if not q_terms:
            return []

        unique_q = list(dict.fromkeys(q_terms))
        base_count = max(1, len(raw_base_terms))
        # Map each base query token to itself + any banking synonyms so coverage counts synonym hits fairly
        term_groups: list[set[str]] = []
        for base_tok in raw_base_terms:
            group = {base_tok}
            syns = BANKING_SYNONYMS.get(base_tok)
            if syns:
                group.update(stem_token(s) for s in syns)
            term_groups.append(group)

        scored: list[tuple[str, float, float]] = []
        for idx, doc_id in enumerate(self._doc_ids):
            if allowed_ids is not None and doc_id not in allowed_ids:
                continue
            tf_map = self._doc_freqs[idx]
            dl = self._doc_lengths[idx]
            if dl == 0:
                continue
            score = 0.0
            for term in unique_q:
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = tf + self._k1 * (1.0 - self._b + self._b * (dl / self._avgdl))
                score += idf * ((tf * (self._k1 + 1.0)) / denom)
            if score > 0.0:
                matched_groups = sum(1 for g in term_groups if any(tf_map.get(t, 0) > 0 for t in g))
                coverage = matched_groups / base_count
                scored.append((doc_id, score, coverage))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]

    def score_query(
        self,
        query: str,
        *,
        top_k: int = 25,
        allowed_ids: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        """Return up to `top_k` `(doc_id, bm25_score)` pairs sorted descending."""
        return [
            (doc_id, score)
            for doc_id, score, _cov in self.score_query_with_coverage(
                query, top_k=top_k, allowed_ids=allowed_ids
            )
        ]
