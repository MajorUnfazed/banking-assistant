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
    "acknowledge": ("acknowledgment", "acknowledgement", "written", "confirmation", "notice"),
    "acknowledgment": ("acknowledge", "acknowledgement", "written", "confirmation", "notice"),
    "acknowledgement": ("acknowledge", "acknowledgment", "written", "confirmation", "notice"),
    "acknowledged": ("acknowledge", "acknowledgment", "written", "confirmation", "notice"),
    "writing": ("written", "acknowledgment", "confirmation"),
    "written": ("writing", "acknowledgment", "confirmation"),
    "inactive": ("dormant", "dormancy", "inactivity"),
    "inactivity": ("inactive", "dormant", "dormancy"),
    "unused": ("dormant", "dormancy", "inactivity"),
    "dormant": ("inactive", "dormancy", "inactivity"),
    "break": ("early", "withdrawal", "premature", "penalty"),
    "premature": ("early", "withdrawal", "penalty"),
    "elderly": ("senior", "citizen"),
    "retired": ("senior", "citizen"),
    "women": ("female", "concession"),
    "female": ("women", "concession"),
    "nris": ("nri", "non", "resident"),
    "abroad": ("international", "foreign", "travel", "overseas"),
    "travelling": ("travel", "international", "abroad"),
    "traveling": ("travel", "international", "abroad"),
    "overdue": ("late", "penalty", "payment", "fee"),
    "late": ("overdue", "penalty", "payment", "fee", "grace"),
    "fdic": ("deposit", "insurance", "coverage"),
    "lost": ("stolen", "replacement", "block", "card"),
    "stolen": ("lost", "replacement", "block", "card"),
    "car": ("auto", "vehicle"),
    "vehicle": ("auto", "car"),
    "mortgage": ("home", "loan"),
    "housing": ("home", "mortgage", "property"),
    "house": ("home", "mortgage", "property"),
    "college": ("education", "student", "university", "tuition"),
    "tuition": ("education", "scholar", "college", "loan"),
    "bounced": ("returned", "insufficient", "check", "fee"),
    "joining": ("annual", "issuance", "fee"),
    "signup": ("annual", "issuance", "welcome", "fee"),
    "borrowing": ("loan", "interest", "apr", "rate"),
    "shopping": ("purchase", "pos", "spending", "daily", "limit"),
    "christmas": ("holiday", "holidays", "branch", "hours", "closed"),
    "thanksgiving": ("holiday", "holidays", "branch", "hours", "closed"),
    "easter": ("holiday", "holidays", "branch", "hours", "closed"),
    "memorial": ("holiday", "holidays", "branch", "hours", "closed"),
    "independence": ("holiday", "holidays", "branch", "hours", "closed"),
    "labor": ("holiday", "holidays", "branch", "hours", "closed"),
    "federal": ("holiday", "holidays", "branch", "hours"),
    "next": ("upcoming", "scheduled", "future"),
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
_NO_PLURAL_STRIP_4 = frozenset({"this", "does", "news", "visa", "bias", "axis", "plus", "less", "pass", "loss", "mass", "boss"})
_SHORT_PLURAL_MAP: dict[str, str] = {"cds": "cd", "fds": "fd", "nris": "nri", "atms": "atm"}


def stem_token(token: str) -> str:
    """Apply conservative English suffix normalization while preserving banking acronyms."""
    if token in _SHORT_PLURAL_MAP:
        return _SHORT_PLURAL_MAP[token]
    if len(token) <= 3 or token.isdigit() or token == "overseas":
        return token
    if len(token) == 4:
        if token.endswith("s") and not token.endswith(("ss", "us", "is")) and token not in _NO_PLURAL_STRIP_4:
            return token[:-1]
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    if token.endswith("ing") and len(token) > 6:
        return token[:-3]
    if token.endswith("ed") and len(token) > 5:
        return token[:-2]
    if token.endswith("es") and len(token) > 5 and token[-3] in "sxzho":
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")) and len(token) > 4:
        return token[:-1]
    return token


def _raw_content_tokens(text: str) -> list[str]:
    """Extract lowercase non-stopword tokens before stemming."""
    return [tok for tok in _TOKEN_RE.findall(text.lower()) if len(tok) > 1 and tok not in STOPWORDS]


def tokenize_text(text: str, *, expand_synonyms: bool = False) -> list[str]:
    """Tokenize and normalize text into BM25 terms with optional banking synonym expansion."""
    out: list[str] = []
    for tok in _raw_content_tokens(text):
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
        raw_tokens = list(dict.fromkeys(_raw_content_tokens(query)))
        q_terms = tokenize_text(query, expand_synonyms=True)
        if not q_terms or not raw_tokens:
            return []

        unique_q = list(dict.fromkeys(q_terms))
        base_count = max(1, len(raw_tokens))
        # Map each raw query token to its stem + any banking synonyms (checked against BOTH raw and stemmed keys)
        term_groups: list[set[str]] = []
        for raw_tok in raw_tokens:
            stemmed = stem_token(raw_tok)
            group = {stemmed}
            syns = BANKING_SYNONYMS.get(raw_tok) or BANKING_SYNONYMS.get(stemmed)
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
