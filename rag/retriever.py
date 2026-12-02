"""True Hybrid (Dense Chroma + BM25Okapi + RRF) & Temporally Version-Aware Banking RAG Retriever."""

import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import chromadb
import numpy as np

from rag.bm25 import BM25Index, tokenize_text
from rag.ingest import LocalSentenceTransformerEmbeddingFunction, get_sentence_transformer
from shared.config import settings
from shared.security import get_logger

logger = get_logger("rag_retriever")

_COMPARISON_RE = re.compile(
    r"(?i)\b(compare|comparison|versus|vs\.?|difference\s+between|side[-\s]by[-\s]side|better\s+between)\b"
)
_VERSION_DIFF_RE = re.compile(
    r"(?i)\b(v\d+(?:\.\d+)?\s+(?:to|vs\.?|versus|and)\s+v\d+(?:\.\d+)?|"
    r"how\s+did\s+.+\s+change|previous\s+version|old\s+vs\.?\s+new|fee\s+change\s+from|superseded\s+fee)\b"
)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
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
_MONTH_END_DAY: dict[int, int] = {
    1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
    7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31,
}

# Lightweight domain query expansion for dense vector recall (abbreviations & common phrasing)
_DENSE_QUERY_EXPANSIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bcds?\b"), "fixed deposit certificate of deposit term deposit"),
    (re.compile(r"(?i)\bbreak\b.*\b(cd|deposit|fd)\b"), "early withdrawal premature withdrawal penalty"),
    (re.compile(r"(?i)\b(65|60)\s*[- ]?year[- ]?old\b"), "senior citizen"),
    (re.compile(r"(?i)\b(unused|inactive)\b.*\baccount\b"), "dormant account dormancy inactivity"),
    (re.compile(r"(?i)\bdispute\b.*\bcharge\b"), "dispute chargeback unauthorized transaction"),
)

# Product qualifiers / external institutions that, if explicitly asked for, must exist in retrieved corpus chunks
_SPECIFIC_QUALIFIER_RE = re.compile(
    r"(?i)\b(student\s+credit|student\s+loan\s+refinanc\w*|medical\s+school|business|commercial|"
    r"small[- ]business|teen|minor|youth|offshore|islamic|sharia|heloc|reverse\s+mortgage|"
    r"payday|pet\s+insurance|travel\s+insurance|life\s+insurance|health\s+insurance|"
    r"margin\s+trading|options\s+trading|jpmorgan|chase|sapphire|wells\s+fargo|citibank|bank\s+of\s+america|hsbc|barclays)\b"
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

_MONETARY_AMOUNT_RE = re.compile(r"\$\d[\d,]*(?:\.\d{2})?")


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw or not raw.strip():
        return None
    try:
        return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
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
    current = today or date.today()
    is_version_diff = bool(_VERSION_DIFF_RE.search(query))

    iso_match = _ISO_DATE_RE.search(query)
    if iso_match:
        parsed = _parse_iso_date(iso_match.group(0))
        if parsed is not None:
            return parsed, is_version_diff

    my_match = _MONTH_YEAR_RE.search(query)
    if my_match:
        month = _MONTH_MAP[my_match.group(1).lower()]
        year = int(my_match.group(2))
        day = _MONTH_END_DAY[month]
        if year == current.year and month == current.month:
            return None, is_version_diff
        return date(year, month, day), is_version_diff

    year_match = _YEAR_RE.search(query)
    if year_match:
        year_str = year_match.group(1) or year_match.group(2)
        if year_str:
            year = int(year_str)
            if year < current.year:
                return date(year, 12, 31), is_version_diff
            if year > current.year:
                return date(year, 1, 15), is_version_diff

    return None, is_version_diff


def _expand_query_for_dense(query: str) -> str:
    extras: list[str] = []
    for pattern, expansion in _DENSE_QUERY_EXPANSIONS:
        if pattern.search(query):
            extras.append(expansion)
    return f"{query} ({'; '.join(extras)})" if extras else query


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

    def to_citation_dict(self) -> dict[str, Any]:
        snippet = self.text.strip()
        if len(snippet) > 360:
            snippet = snippet[:357].rstrip() + "..."
        return {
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
) -> tuple[bool, str | None]:
    """Detect incompatible fee/limit figures across distinct ACTIVE docs covering the same topic."""
    if len(chunks) < 2:
        return False, None

    # Only flag when >=2 distinct ACTIVE documents with the SAME product_name and high query relevance
    # state conflicting dollar amounts on the same metric line (e.g., two active fee schedules).
    by_product: dict[str, list[RetrievedChunk]] = {}
    for chunk in chunks:
        if chunk.validity_status == "ACTIVE" and chunk.score >= 0.50:
            by_product.setdefault(chunk.product_name.lower(), []).append(chunk)

    q_terms = set(tokenize_text(query, expand_synonyms=False))
    for _prod, prod_chunks in by_product.items():
        distinct_docs = {c.document_id for c in prod_chunks}
        if len(distinct_docs) < 2:
            continue
        metric_amounts: dict[str, set[str]] = {}
        for chunk in prod_chunks:
            for line in chunk.text.splitlines():
                line_terms = set(tokenize_text(line, expand_synonyms=False))
                if not (line_terms & q_terms):
                    continue
                amounts = _MONETARY_AMOUNT_RE.findall(line)
                if len(amounts) == 1:
                    metric_amounts.setdefault(chunk.document_id, set()).add(amounts[0])
        if len(metric_amounts) >= 2:
            val_sets = list(metric_amounts.values())
            if val_sets[0] and val_sets[1] and val_sets[0].isdisjoint(val_sets[1]):
                doc_list = ", ".join(sorted(metric_amounts.keys()))
                return (
                    True,
                    f"Active documents ({doc_list}) report conflicting figures for this policy topic.",
                )
    return False, None


class BankingRAGRetriever:
    """True Hybrid (Dense Chroma + BM25Okapi + RRF) and temporally version-aware RAG retriever."""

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
        self._chroma_path = chroma_path if chroma_path is not None else settings.resolve_path(settings.chroma_path)
        self._collection_name = collection_name
        self._embed_fn = LocalSentenceTransformerEmbeddingFunction()
        self._client = chromadb.PersistentClient(path=str(self._chroma_path))
        self._collection = self._client.get_or_create_collection(
            name=self._collection_name,
            embedding_function=self._embed_fn,
            metadata={"hnsw:space": "cosine"},
        )
        # Cached corpus snapshot for BM25 + exact cosine lookup on BM25-rescued chunks
        self._cached_count: int = -1
        self._cached_ids: list[str] = []
        self._cached_docs: dict[str, str] = {}
        self._cached_metas: dict[str, dict[str, Any]] = {}
        self._cached_embeddings: dict[str, np.ndarray] = {}
        self._bm25: BM25Index | None = None
        self._superseded_by_map: dict[str, str] = {}
        self._corpus_products: set[str] = set()

    def chunk_count(self) -> int:
        return int(self._collection.count())

    def _ensure_index_loaded(self) -> None:
        count = self.chunk_count()
        if count == self._cached_count and self._bm25 is not None:
            return
        self._cached_count = count
        if count == 0:
            self._cached_ids = []
            self._cached_docs = {}
            self._cached_metas = {}
            self._cached_embeddings = {}
            self._bm25 = BM25Index([], [])
            self._superseded_by_map = {}
            self._corpus_products = set()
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
        for meta in metas:
            doc_id = str(meta.get("document_id", ""))
            sup = str(meta.get("superseded_by", "") or "").strip()
            if doc_id and sup:
                self._superseded_by_map[doc_id] = sup
            prod = str(meta.get("product_name", "") or "").strip()
            if prod:
                self._corpus_products.add(prod)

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
    ) -> bool:
        status = str(meta.get("validity_status", "ACTIVE")).upper()
        if status == "CONFLICTING":
            return False
        if include_inactive:
            return True

        eff = _parse_iso_date(str(meta.get("effective_date", "")))
        exp = _parse_iso_date(str(meta.get("expiry_date", "")))

        if not is_historical_or_future:
            # Default current-policy mode: must be ACTIVE and effective on or before today, not expired
            if status != "ACTIVE":
                return False
            if eff is not None and eff > today:
                return False
            if exp is not None and exp < today:
                return False
            return True

        # Explicit point-in-time query (past or future): select docs whose [effective_date, expiry_date] covers ref_date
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

    def _hybrid_search(
        self,
        query: str,
        *,
        allowed_ids: set[str],
        n_results: int = 20,
        prefer_newest: bool = True,
    ) -> list[RetrievedChunk]:
        """Fuse independent Dense Chroma search and BM25Okapi search via RRF + calibrated scoring."""
        if not allowed_ids or self._bm25 is None:
            return []

        dense_query = _expand_query_for_dense(query)
        model = get_sentence_transformer()
        q_vec = np.asarray(
            model.encode([dense_query], normalize_embeddings=True, show_progress_bar=False)[0],
            dtype=np.float32,
        )

        # 1. Exact cosine similarity over allowed chunks (fast vectorized dot product on normalized embeddings)
        dense_pairs: list[tuple[str, float]] = []
        for cid in allowed_ids:
            vec = self._cached_embeddings.get(cid)
            if vec is None:
                continue
            sim = float(np.dot(q_vec, vec))
            dense_pairs.append((cid, max(0.0, min(1.0, sim))))
        dense_pairs.sort(key=lambda pair: pair[1], reverse=True)
        dense_top = dense_pairs[: max(n_results, 20)]
        dense_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _) in enumerate(dense_top)}
        dense_score_map: dict[str, float] = dict(dense_pairs)

        # 2. Independent BM25Okapi lexical search with query-term coverage over allowed chunks
        bm25_top = self._bm25.score_query_with_coverage(query, top_k=max(n_results, 20), allowed_ids=allowed_ids)
        bm25_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _, _) in enumerate(bm25_top)}
        bm25_raw_map: dict[str, float] = {cid: raw for cid, raw, _ in bm25_top}
        bm25_cov_map: dict[str, float] = {cid: cov for cid, _, cov in bm25_top}
        max_bm25 = max([s for _, s, _ in bm25_top] + [5.0])

        # 3. Union of Dense + BM25 candidates fused via Reciprocal Rank Fusion
        candidate_ids = list(dict.fromkeys([cid for cid, _ in dense_top] + [cid for cid, _, _ in bm25_top]))
        q_lower = query.lower()
        max_rrf = 2.0 / (self.RRF_K + 1)

        results: list[RetrievedChunk] = []
        for cid in candidate_ids:
            meta = self._cached_metas[cid]
            text = self._cached_docs[cid]
            d_sim = dense_score_map.get(cid, 0.0)
            b_raw = bm25_raw_map.get(cid, 0.0)
            b_cov = bm25_cov_map.get(cid, 0.0)
            # Weight BM25 strength by query-term coverage so a single stray word match cannot inflate score
            b_norm = min(1.0, (b_raw / max_bm25) * (0.25 + 0.75 * b_cov)) if b_raw > 0 else 0.0

            rrf_val = 0.0
            if cid in dense_rank:
                rrf_val += 1.0 / (self.RRF_K + dense_rank[cid])
            if cid in bm25_rank:
                rrf_val += 1.0 / (self.RRF_K + bm25_rank[cid])
            rrf_norm = min(1.0, rrf_val / max_rrf) * (0.35 + 0.65 * max(d_sim, b_cov))

            # Calibrated hybrid confidence combining semantic cosine, coverage-weighted BM25, and RRF consensus
            combined = 0.56 * d_sim + 0.24 * b_norm + 0.20 * rrf_norm

            # Exact document_id or product_name bonus (non-overfitting modest boost)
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

            final_score = min(1.0, combined)
            page_raw = int(meta.get("page", 0) or 0)
            results.append(
                RetrievedChunk(
                    chunk_id=cid,
                    text=text,
                    score=final_score,
                    dense_score=d_sim,
                    bm25_score=b_norm,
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

        # 1. Dynamic match against actual corpus product_names (generalizes to newly added docs)
        for prod in sorted(self._corpus_products):
            prod_l = prod.lower()
            if prod_l in q_lower and prod not in found:
                found.append(prod)

        # 2. Alias match for natural phrasing ("savings account", "auto loan", "wire policy")
        for canonical, aliases in _PRODUCT_ALIASES.items():
            if canonical in found:
                continue
            if canonical in self._corpus_products and any(alias in q_lower for alias in aliases):
                found.append(canonical)
        return found

    def _has_unmatched_product_qualifier(self, query: str, chunks: list[RetrievedChunk]) -> str | None:
        """Return an explicitly requested product qualifier absent from all top chunks (OOC trap guard)."""
        matches = _SPECIFIC_QUALIFIER_RE.findall(query)
        if not matches:
            return None
        corpus_blob = " ".join(
            f"{c.product_name} {c.section} {c.segment} {c.text}".lower() for c in chunks[:4]
        )
        # Strip non-product phrases like 'business day(s)' so 'business account' isn't fooled by settlement times
        corpus_cleaned = re.sub(r"\bbusiness\s+days?\b", "", corpus_blob)
        for raw_qual in matches:
            qual = raw_qual.lower().strip()
            if qual == "business" and re.search(r"(?i)\bbusiness\s+days?\b", query):
                continue
            if qual not in corpus_cleaned:
                return raw_qual
        return None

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
        """Execute hybrid Dense+BM25+RRF retrieval with temporal versioning, conflict, and abstention guards."""
        started = time.perf_counter()
        self._ensure_index_loaded()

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

        today = date.today()
        explicit_date = _parse_iso_date(as_of_date) if as_of_date else None
        inferred_date, is_version_diff = extract_temporal_intent(query, today=today)
        ref_date = explicit_date or inferred_date or today
        is_historical_or_future = (explicit_date is not None) or (inferred_date is not None)
        ref_date_str = ref_date.strftime("%Y-%m-%d")

        compared_products = self._detect_compared_products(query)
        is_comparison = bool(_COMPARISON_RE.search(query)) or len(compared_products) >= 2

        cat_filter = category.strip().lower() if category else None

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
            ):
                eligible_ids.add(cid)

        # For future point-in-time queries, if an UPCOMING version exists for a product, prefer it over older ACTIVE
        if is_historical_or_future and ref_date > today:
            upcoming_products = {
                str(self._cached_metas[cid].get("product_name", ""))
                for cid in eligible_ids
                if str(self._cached_metas[cid].get("validity_status", "")).upper() == "UPCOMING"
            }
            if upcoming_products:
                eligible_ids = {
                    cid
                    for cid in eligible_ids
                    if not (
                        str(self._cached_metas[cid].get("product_name", "")) in upcoming_products
                        and str(self._cached_metas[cid].get("validity_status", "")).upper() != "UPCOMING"
                    )
                }

        active_candidates = self._hybrid_search(
            query,
            allowed_ids=eligible_ids,
            n_results=max(top_k * 3, 20),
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
                # Card tier personalization applies strictly to card products (prevents 'GOLD' boosting Gold Loans!)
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
                per_prod = self._hybrid_search(query, allowed_ids=prod_ids, n_results=3)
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

        # Query non-ACTIVE documents for conflict, expired-only, and supersession awareness
        inactive_candidates = self._hybrid_search(
            query,
            allowed_ids=inactive_ids,
            n_results=8,
        )

        best_active = active_candidates[0] if active_candidates else None
        best_inactive = inactive_candidates[0] if inactive_candidates else None

        conflict_chunks = [c for c in inactive_candidates if c.validity_status == "CONFLICTING"]
        expired_chunks = [c for c in inactive_candidates if c.validity_status == "EXPIRED"]
        superseded_chunks = [c for c in inactive_candidates if c.validity_status == "SUPERSEDED"]
        upcoming_chunks = [c for c in inactive_candidates if c.validity_status == "UPCOMING"]

        # 1. Explicit pre-tagged CONFLICTING sources check (must outscore EXPIRED candidates too)
        if (
            not is_historical_or_future
            and conflict_chunks
            and conflict_chunks[0].score >= self.INACTIVE_MATCH_THRESHOLD
            and (not expired_chunks or conflict_chunks[0].score >= expired_chunks[0].score)
            and (best_active is None or conflict_chunks[0].score > best_active.score + 0.03)
        ):
            conflict_group = conflict_chunks[0].conflict_group
            group_chunks = [c for c in conflict_chunks if c.conflict_group == conflict_group] or conflict_chunks[:2]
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

        # 2. Content-level active numeric conflict detection
        if not is_historical_or_future and not is_version_diff and active_candidates:
            has_active_conflict, conflict_msg = detect_active_numeric_conflicts(active_candidates[:5], query)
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

        # 3. Expired-only check (only when asking about current policy, not historical 2023/2024 lookup)
        if (
            not is_historical_or_future
            and expired_chunks
            and expired_chunks[0].score >= self.INACTIVE_MATCH_THRESHOLD
            and (best_active is None or expired_chunks[0].score > best_active.score + 0.04)
        ):
            return RetrievalResult(
                query=query,
                chunks=[],
                obsolete_chunks=expired_chunks[:2],
                abstain=True,
                abstain_reason="OBSOLETE_SOURCE_ONLY",
                superseded_notice=(
                    f"Only an EXPIRED document ({expired_chunks[0].document_id} v{expired_chunks[0].version}, "
                    f"effective {expired_chunks[0].effective_date}"
                    f"{', expired ' + expired_chunks[0].expiry_date if expired_chunks[0].expiry_date else ''}) "
                    "matches this query; no active policy exists."
                ),
                conflict_detected=False,
                is_comparison=is_comparison,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=ref_date_str,
            )

        # 4. Low-relevance OR unmatched product-qualifier abstention (out-of-corpus guard)
        strong_bm25_rescue = best_active is not None and best_active.bm25_score >= 0.65 and best_active.dense_score >= 0.25
        below_threshold = (
            best_active is None
            or best_active.score < self.ACTIVE_RELEVANCE_THRESHOLD
            or (best_active.dense_score < self.DENSE_FLOOR_THRESHOLD and not strong_bm25_rescue)
        )
        unmatched_qualifier = (
            self._has_unmatched_product_qualifier(query, active_candidates)
            if (best_active is not None and not below_threshold)
            else None
        )
        if below_threshold or unmatched_qualifier is not None:
            obsolete_fallback = (
                [best_inactive]
                if (
                    not is_historical_or_future
                    and unmatched_qualifier is None
                    and best_inactive is not None
                    and best_inactive.validity_status == "EXPIRED"
                    and best_inactive.score >= self.INACTIVE_MATCH_THRESHOLD
                )
                else []
            )
            reason = "OBSOLETE_SOURCE_ONLY" if obsolete_fallback else "INSUFFICIENT_EVIDENCE"
            notice = (
                f"No active Horizon Sandbox Bank policy covers '{unmatched_qualifier}'."
                if unmatched_qualifier is not None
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
                # Always keep compared products above a modest floor
                if cand.score >= 0.30:
                    selected.append(cand)
            elif cand.score >= min_tail_score:
                selected.append(cand)

        selected_doc_ids = {c.document_id for c in selected}

        # 6. Multi-hop supersession & temporal notice generation
        superseded_notice: str | None = None
        relevant_superseded: list[RetrievedChunk] = []

        if is_historical_or_future and ref_date < today:
            top_hist = selected[0]
            superseded_notice = (
                f"Historical point-in-time policy as of {ref_date_str}: "
                f"{top_hist.document_id} v{top_hist.version} (effective {top_hist.effective_date}"
                f"{', superseded ' + top_hist.expiry_date if top_hist.expiry_date else ''})."
            )
        elif is_historical_or_future and ref_date > today:
            top_fut = selected[0]
            superseded_notice = (
                f"Scheduled future policy as of {ref_date_str}: "
                f"{top_fut.document_id} v{top_fut.version} (effective {top_fut.effective_date}, status {top_fut.validity_status})."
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
                superseded_notice = (
                    f"Active policy {replacement.document_id} v{replacement.version} "
                    f"(effective {replacement.effective_date}) supersedes obsolete "
                    f"{old.document_id} v{old.version} (effective {old.effective_date})."
                )
            elif upcoming_chunks:
                # Surface informational notice if a scheduled future update exists for the top active product
                top_prod = selected[0].product_name
                matching_upcoming = [u for u in upcoming_chunks if u.product_name == top_prod and u.score >= 0.40]
                if matching_upcoming:
                    u = matching_upcoming[0]
                    superseded_notice = (
                        f"Note: Scheduled future update {u.document_id} v{u.version} takes effect on "
                        f"{u.effective_date} (not yet active as of {today.strftime('%Y-%m-%d')})."
                    )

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
