"""True Hybrid (Dense Chroma HNSW + BM25Okapi + RRF + CrossEncoder Reranker) & Temporally Version-Aware RAG Retriever."""

import hashlib
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import chromadb
import numpy as np

from rag.bm25 import BM25Index, stem_token
from rag.grounding import (
    _WORD_RE,
    check_corpus_entity_grounding,
    detect_active_numeric_conflicts,
)
from rag.ingest import (
    _MANIFEST_FILENAME,
    LocalSentenceTransformerEmbeddingFunction,
    get_sentence_transformer,
)
from rag.temporal import (
    extract_temporal_intent,
    extract_version_diff_upper_date,
    is_chunk_effective_on,
    parse_iso_date,
    select_latest_rolled_upcoming_ids,
)
from shared.config import settings
from shared.fx_state import env_bool
from shared.security import get_logger

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder

logger = get_logger("rag_retriever")

# Backward-compatible re-exports for callers importing temporal/grounding helpers from rag.retriever
_parse_iso_date = parse_iso_date
__all__ = [
    "BankingRAGRetriever",
    "RetrievalResult",
    "RetrievedChunk",
    "check_corpus_entity_grounding",
    "detect_active_numeric_conflicts",
    "extract_temporal_intent",
    "format_citation",
    "get_cross_encoder",
]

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

# General banking vocabulary expansions for dense vector + CrossEncoder recall
_DENSE_QUERY_EXPANSIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bcds?\b"), "fixed deposit certificate of deposit term deposit"),
    (re.compile(r"(?i)\bbreak\b.*\b(cd|deposit|fd)\b"), "early withdrawal premature withdrawal penalty"),
    (re.compile(r"(?i)\b([6-9]\d)\s*[- ]?year[- ]?old\b"), "senior citizen"),
    (re.compile(r"(?i)\b(unused|inactive|(?:haven'?t|not)\s+(?:used|touched|accessed))\b.*\baccount\b"), "dormant account dormancy inactivity"),
    (re.compile(r"(?i)\b(dispute|fraudulent|unauthorized)\b.*\b(charge|purchase|transaction)\b"), "dispute chargeback unauthorized transaction"),
    (re.compile(r"(?i)(?:\b(late|miss(?:ed)?|overdue)\b.*\b(pay|payment|bill|card|emi)\b|\b(pay|payment|bill|card|emi)\b.*\b(late|miss(?:ed)?|overdue)\b)"), "late payment fee penalty grace period"),
    (re.compile(r"(?i)\b(women|female)\b.*\b(loan|education|discount|concession)\b"), "female student concession education loan"),
    (re.compile(r"(?i)\b(travel(?:l?ing)?|abroad|overseas)\b.*\b(card|notify|notice|use)\b"), "travel notice card abroad foreign transaction"),
    (re.compile(r"(?i)\b(christmas|thanksgiving|easter|memorial\s+day|independence\s+day|labor\s+day|new\s+year)\b"), "federal holiday branch hours closed"),
    (re.compile(r"(?i)\bfdic\b"), "deposit insurance policy coverage limit"),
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
    amends_topics: str = ""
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
            self._reconnect_collection()
            return int(self._collection.count())

    def _compute_cache_signature(self, count: int) -> tuple[int, str]:
        """Return a change-sensitive signature combining chunk count and manifest/content digest."""
        manifest_path = self._chroma_path / _MANIFEST_FILENAME
        if manifest_path.exists():
            try:
                return (count, hashlib.sha256(manifest_path.read_bytes()).hexdigest())
            except OSError:
                pass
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

            try:
                snapshot = self._collection.get(include=["documents", "metadatas", "embeddings"])
            except Exception:
                self._reconnect_collection()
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

    def _build_alias_vocab(self, eligible_vocab: set[str]) -> set[str]:
        """Collect single-word aliases strictly from active corpus product aliases (never expired-only synonyms)."""
        _ = eligible_vocab
        aliases: set[str] = set()
        for prod, prod_aliases in _PRODUCT_ALIASES.items():
            if prod not in self._corpus_products:
                continue
            for phrase in prod_aliases:
                toks = _WORD_RE.findall(phrase.lower())
                if len(toks) == 1:
                    aliases.add(toks[0])
                    aliases.add(stem_token(toks[0]))
        return aliases

    def _query_chroma_dense(
        self,
        q_vec: np.ndarray,
        *,
        allowed_ids: set[str],
        n_results: int,
        chroma_where: dict[str, Any] | None = None,
    ) -> tuple[list[tuple[str, float]], dict[str, float]]:
        """Execute real ChromaDB HNSW vector query (`collection.query()`) over cosine space."""
        if not allowed_ids or self._cached_count == 0:
            return [], {}

        query_k = min(self._cached_count, max(n_results * 3, 40))
        if chroma_where:
            matched_where_count = sum(
                1
                for meta in self._cached_metas.values()
                if all(str(meta.get(k, "")).lower() == str(v).lower() for k, v in chroma_where.items() if not k.startswith("$"))
            )
            if "$and" not in chroma_where and matched_where_count > 0:
                query_k = min(query_k, matched_where_count)
            elif "$and" in chroma_where:
                clauses = chroma_where["$and"]
                and_count = sum(
                    1
                    for meta in self._cached_metas.values()
                    if all(
                        str(meta.get(k, "")).lower() == str(v).lower()
                        for clause in clauses
                        for k, v in clause.items()
                    )
                )
                if and_count > 0:
                    query_k = min(query_k, and_count)
        query_kwargs: dict[str, Any] = {
            "query_embeddings": [q_vec.tolist()],
            "n_results": max(1, query_k),
            "include": ["distances"],
        }
        if chroma_where:
            query_kwargs["where"] = chroma_where

        dense_score_map: dict[str, float] = {}
        dense_pairs: list[tuple[str, float]] = []
        try:
            res = self._collection.query(**query_kwargs)
            res_ids = (res.get("ids") or [[]])[0]
            res_dists = (res.get("distances") or [[]])[0]
            for cid, dist in zip(res_ids, res_dists, strict=False):
                cid_str = str(cid)
                if cid_str not in allowed_ids:
                    continue
                sim = max(0.0, min(1.0, 1.0 - float(dist)))
                dense_score_map[cid_str] = sim
                dense_pairs.append((cid_str, sim))
        except Exception as exc:
            logger.warning("Chroma HNSW query fallback triggered (%s); using cached embeddings.", exc)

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

        dense_top, dense_score_map = self._query_chroma_dense(
            q_vec,
            allowed_ids=allowed_ids,
            n_results=max(n_results, 20),
            chroma_where=chroma_where,
        )
        dense_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _) in enumerate(dense_top)}

        bm25_top = self._bm25.score_query_with_coverage(query, top_k=max(n_results, 20), allowed_ids=allowed_ids)
        bm25_rank: dict[str, int] = {cid: idx + 1 for idx, (cid, _, _) in enumerate(bm25_top)}
        bm25_raw_map: dict[str, float] = {cid: raw for cid, raw, _ in bm25_top}
        bm25_cov_map: dict[str, float] = {cid: cov for cid, _, cov in bm25_top}
        max_bm25 = max([s for _, s, _ in bm25_top] + [8.0])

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

            if (
                "debit card" in q_lower
                and "credit card" not in q_lower
                and "credit card" in prod_name.lower()
                and "debit" not in prod_name.lower()
            ):
                combined = max(0.0, combined - 0.12)

            prelim.append((cid, min(1.0, combined), d_sim, b_norm))

        prelim.sort(key=lambda item: item[1], reverse=True)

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
        tail_ce_prob = min(0.15, min(rerank_probs.values())) if rerank_probs else 0.0

        results: list[RetrievedChunk] = []
        for cid, base_score, d_sim, b_norm in prelim:
            meta = self._cached_metas[cid]
            text = self._cached_docs[cid]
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
                    document_id=str(meta["document_id"]),
                    source=str(meta["source"]),
                    version=str(meta["version"]),
                    effective_date=str(meta["effective_date"]),
                    expiry_date=str(meta.get("expiry_date", "")),
                    validity_status=str(meta["validity_status"]),
                    section=str(meta["section"]),
                    page=page_raw if page_raw > 0 else None,
                    product_name=str(meta["product_name"]),
                    product_category=str(meta["product_category"]),
                    segment=str(meta["segment"]),
                    superseded_by=str(meta.get("superseded_by", "")),
                    conflict_group=str(meta.get("conflict_group", "")),
                    amends_topics=str(meta.get("amends_topics", "")),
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
            if prod.lower() in q_lower and prod not in found:
                found.append(prod)
        for canonical, aliases in _PRODUCT_ALIASES.items():
            if canonical in found:
                continue
            if canonical in self._corpus_products and any(alias in q_lower for alias in aliases):
                found.append(canonical)
        return found

    def _partition_temporal_ids(
        self,
        *,
        cat_filter: str | None,
        ref_date: date,
        today: date,
        include_inactive: bool,
        is_historical_or_future: bool,
        has_point_in_time_bound: bool,
        max_version_diff_year: int | None,
        max_version_diff_date: date | None = None,
    ) -> tuple[set[str], set[str], dict[str, set[str]]]:
        """Partition chunk IDs into temporally eligible vs inactive sets, tie-breaking multiple UPCOMING versions."""
        eligible_ids: set[str] = set()
        inactive_ids: set[str] = set()
        for cid, meta in self._cached_metas.items():
            if cat_filter and str(meta.get("product_category", "")).lower() != cat_filter:
                continue
            status = str(meta.get("validity_status", "ACTIVE")).upper()
            if status in {"SUPERSEDED", "EXPIRED", "CONFLICTING", "UPCOMING"}:
                inactive_ids.add(cid)
            if is_chunk_effective_on(
                meta,
                ref_date=ref_date,
                today=today,
                include_inactive=include_inactive,
                is_historical_or_future=is_historical_or_future,
                has_point_in_time_bound=has_point_in_time_bound,
                max_version_diff_year=max_version_diff_year,
                max_version_diff_date=max_version_diff_date,
            ):
                eligible_ids.add(cid)

        rolled_by_prod: dict[str, set[str]] = {}
        if not include_inactive:
            eligible_ids, rolled_by_prod = select_latest_rolled_upcoming_ids(
                eligible_ids, self._cached_metas, ref_date=ref_date
            )
        return eligible_ids, inactive_ids, rolled_by_prod

    @staticmethod
    def _chunk_matches_amended_topics(chunk: RetrievedChunk, declared_topics: set[str]) -> bool:
        """Return True if a predecessor chunk's section/header belongs to any topic in `declared_topics`."""
        sec_lower = chunk.section.lower()
        target_str = sec_lower
        if sec_lower in {"overview", "general", "general overview"}:
            first_line = chunk.text.splitlines()[0].lower() if chunk.text else ""
            target_str = f"{sec_lower} {first_line}"
        words = set(_WORD_RE.findall(target_str))
        words_and_stems = words | {stem_token(w) for w in words}
        for topic in declared_topics:
            t_parts = [p for p in topic.replace("-", "_").split("_") if p]
            if t_parts and all(
                (p in words_and_stems or stem_token(p) in words_and_stems) for p in t_parts
            ):
                return True
        return False

    def _apply_roll_forward_precedence(
        self,
        candidates: list[RetrievedChunk],
        rolled_by_prod: dict[str, set[str]],
        query: str = "",
    ) -> list[RetrievedChunk]:
        """Prefer rolled-forward UPCOMING versions for amended topics while preserving un-amended sections."""
        if not rolled_by_prod or not candidates:
            return candidates

        q_lower = query.lower()
        topic_qualifiers = ("incoming", "recall", "cancellation", "investigation", "limit", "limits")
        suppressed_chunk_ids: set[str] = set()
        demote_after_upcoming: dict[str, set[str]] = {}
        for prod, upcoming_cids in rolled_by_prod.items():
            up_matches = [c for c in candidates if c.chunk_id in upcoming_cids]
            old_matches = [
                c for c in candidates if c.product_name == prod and c.validity_status != "UPCOMING"
            ]
            if not up_matches or not old_matches:
                continue
            best_up = up_matches[0]
            best_old = old_matches[0]
            best_old_hybrid = best_old.hybrid_score
            up_blob = "\n".join(c.text.lower() for c in up_matches)
            ce_ok = best_up.rerank_score is None or best_up.rerank_score >= -1.0
            if not ce_ok or not (best_up.score >= 0.50 or best_up.hybrid_score >= best_old_hybrid - 0.08):
                continue

            declared_topics = {
                t.strip().lower()
                for u in up_matches
                for t in u.amends_topics.split(",")
                if t.strip()
            }
            if declared_topics:
                for old_c in old_matches:
                    unamended_for_query = bool(q_lower) and any(
                        re.search(rf"\b{kw}\b", q_lower)
                        and not re.search(rf"\b{kw}\b", up_blob)
                        and re.search(rf"\b{kw}\b", old_c.text.lower())
                        for kw in topic_qualifiers
                    )
                    if self._chunk_matches_amended_topics(old_c, declared_topics):
                        if not unamended_for_query:
                            suppressed_chunk_ids.add(old_c.chunk_id)
                    elif (
                        not unamended_for_query
                        and best_up.rerank_score is not None
                        and old_c.rerank_score is not None
                        and best_up.rerank_score > old_c.rerank_score + 1.0
                    ):
                        demote_after_upcoming.setdefault(prod, set()).add(old_c.chunk_id)
            else:
                old_covers_unamended_topic = bool(q_lower) and any(
                    re.search(rf"\b{kw}\b", q_lower)
                    and not re.search(rf"\b{kw}\b", up_blob)
                    and any(re.search(rf"\b{kw}\b", old_c.text.lower()) for old_c in old_matches[:3])
                    for kw in topic_qualifiers
                )
                old_clearly_better = old_covers_unamended_topic or (
                    best_up.rerank_score is not None
                    and best_old.rerank_score is not None
                    and best_old.rerank_score > best_up.rerank_score + 1.5
                )
                if not old_clearly_better:
                    for old_c in old_matches:
                        suppressed_chunk_ids.add(old_c.chunk_id)

        filtered = [c for c in candidates if c.chunk_id not in suppressed_chunk_ids] or candidates
        if demote_after_upcoming:
            all_demoted = {cid for cids in demote_after_upcoming.values() for cid in cids}
            reordered: list[RetrievedChunk] = []
            held: list[RetrievedChunk] = []
            for item in filtered:
                if item.chunk_id in all_demoted:
                    held.append(item)
                else:
                    reordered.append(item)
            filtered = reordered + held
        return filtered

    def _apply_personalization_and_comparison(
        self,
        query: str,
        active_candidates: list[RetrievedChunk],
        *,
        eligible_ids: set[str],
        cat_filter: str | None,
        is_comparison: bool,
        compared_products: list[str],
        customer_segment: str | None,
        card_tiers: list[str] | None,
    ) -> list[RetrievedChunk]:
        """Apply soft segment/card-tier boosts and round-robin comparison product coverage."""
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
                if item.product_category == "cards" and tier_tokens:
                    item_meta_l = f"{item.product_name} {item.section}".lower()
                    for tok in tier_tokens:
                        tok_words = [
                            w for w in re.findall(r"[a-z]+", tok.lower()) if w not in {"horizon", "card", "bank"}
                        ]
                        if tok_words and all(w in item_meta_l for w in tok_words):
                            bonus += 0.07
                            break
                boosted.append(
                    RetrievedChunk(**{**item.__dict__, "score": min(1.0, item.score + bonus)})
                    if bonus > 0.0
                    else item
                )
            boosted.sort(key=lambda c: (c.score, c.effective_date), reverse=True)
            active_candidates = boosted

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
                prod_where: dict[str, Any] = (
                    {"product_name": prod}
                    if not cat_filter
                    else {"$and": [{"product_category": cat_filter}, {"product_name": prod}]}
                )
                per_prod = self._hybrid_search(
                    query,
                    allowed_ids=prod_ids,
                    n_results=3,
                    chroma_where=prod_where,
                    use_reranker=True,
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

        return active_candidates

    def _check_conflict_and_expired_abstentions(
        self,
        *,
        query: str,
        active_candidates: list[RetrievedChunk],
        inactive_candidates: list[RetrievedChunk],
        ref_date: date,
        ref_date_str: str,
        is_historical_or_future: bool,
        is_version_diff: bool,
        is_comparison: bool,
        started: float,
    ) -> RetrievalResult | None:
        """Return an abstention RetrievalResult if conflicting schedules or expired-only evidence govern the query."""
        best_active = active_candidates[0] if active_candidates else None
        active_baseline = best_active.hybrid_score if best_active is not None else 0.0
        conflict_chunks = [c for c in inactive_candidates if c.validity_status == "CONFLICTING"]
        expired_chunks = [c for c in inactive_candidates if c.validity_status == "EXPIRED"]

        # 1. Explicit pre-tagged CONFLICTING sources
        effective_conflicts = [
            c
            for c in conflict_chunks
            if (parse_iso_date(c.effective_date) is None or parse_iso_date(c.effective_date) <= ref_date)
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
                superseded_notice="Conflicting policy schedules were found for this topic; abstaining until reconciled.",
                conflict_detected=True,
                is_comparison=is_comparison,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                as_of_date=ref_date_str,
            )

        # 2. Content-level active numeric conflict detection (normalized & unit-separated `$` and `%`)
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

        # 3. Expired-only check (apples-to-apples hybrid score + dense floor)
        already_expired = [
            c
            for c in expired_chunks
            if (parse_iso_date(c.expiry_date) is None or ref_date > parse_iso_date(c.expiry_date))
        ]
        expired_bm25_floor = 0.15 if self._cached_count <= 5 else 0.30
        if (
            not is_version_diff
            and already_expired
            and already_expired[0].score >= self.INACTIVE_MATCH_THRESHOLD
            and already_expired[0].dense_score >= 0.50
            and already_expired[0].bm25_score >= expired_bm25_floor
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

        return None

    def _build_temporal_notice(
        self,
        *,
        selected: list[RetrievedChunk],
        superseded_chunks: list[RetrievedChunk],
        upcoming_chunks: list[RetrievedChunk],
        ref_date: date,
        today: date,
        ref_date_str: str,
        is_historical_or_future: bool,
    ) -> tuple[str | None, list[RetrievedChunk]]:
        """Build historical, scheduled-future, supersession, or upcoming-update provenance notices."""
        notice_parts: list[str] = []
        relevant_superseded: list[RetrievedChunk] = []
        selected_doc_ids = {c.document_id for c in selected}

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
            if upcoming_chunks:
                top_prod = selected[0].product_name
                matching_upcoming = [
                    u
                    for u in upcoming_chunks
                    if u.product_name == top_prod
                    and u.score >= 0.40
                    and (parse_iso_date(u.effective_date) is not None and parse_iso_date(u.effective_date) > today)
                ]
                if matching_upcoming:
                    u = matching_upcoming[0]
                    notice_parts.append(
                        f"Note: Scheduled future update {u.document_id} v{u.version} takes effect on "
                        f"{u.effective_date} (not yet active as of {today.strftime('%Y-%m-%d')})."
                    )

        return (" ".join(notice_parts) if notice_parts else None), relevant_superseded[:2]

    def check_query_grounding(self, query: str) -> str | None:
        """Return the ungrounded product/entity phrase if query asks about an out-of-corpus offering, else None."""
        self._ensure_index_loaded()
        if self._cached_count == 0 or not query or not query.strip():
            return None

        today = settings.get_reference_date()
        inferred_date, is_version_diff = extract_temporal_intent(query, today=today)
        if is_version_diff:
            return None

        ref_date = inferred_date or today
        is_historical_or_future = ref_date != today
        has_point_in_time_bound = inferred_date is not None
        eligible_ids, inactive_ids, rolled_by_prod = self._partition_temporal_ids(
            cat_filter=None,
            ref_date=ref_date,
            today=today,
            include_inactive=False,
            is_historical_or_future=is_historical_or_future,
            has_point_in_time_bound=has_point_in_time_bound,
            max_version_diff_year=None,
            max_version_diff_date=None,
        )
        if not eligible_ids:
            return None

        active_candidates = self._hybrid_search(
            query,
            allowed_ids=eligible_ids,
            n_results=15,
            chroma_where=None,
            use_reranker=True,
        )
        active_candidates = self._apply_roll_forward_precedence(
            active_candidates, rolled_by_prod, query=query
        )
        best_active = active_candidates[0] if active_candidates else None

        if inactive_ids:
            inactive_candidates = self._hybrid_search(
                query,
                allowed_ids=inactive_ids,
                n_results=5,
                chroma_where=None,
                use_reranker=False,
            )
            best_inactive = inactive_candidates[0] if inactive_candidates else None
            expired_bm25_floor = 0.15 if self._cached_count <= 5 else 0.30
            if any(
                c.validity_status == "CONFLICTING" and c.score >= 0.30
                for c in inactive_candidates
            ):
                return None
            if (
                best_inactive is not None
                and best_inactive.validity_status == "EXPIRED"
                and best_inactive.dense_score >= 0.50
                and best_inactive.bm25_score >= expired_bm25_floor
                and best_inactive.score >= self.INACTIVE_MATCH_THRESHOLD
                and (best_active is None or best_inactive.score > best_active.score)
            ):
                return None

        eligible_vocab: set[str] = set()
        eligible_texts: list[str] = []
        for cid in eligible_ids:
            eligible_vocab.update(self._chunk_vocab.get(cid, ()))
            eligible_texts.append(self._cached_docs.get(cid, ""))
        alias_vocab = self._build_alias_vocab(eligible_vocab)

        def _check_single_query(q_text: str, precomputed: list[RetrievedChunk] | None = None) -> str | None:
            cands = precomputed
            if cands is None:
                cands = self._hybrid_search(
                    q_text,
                    allowed_ids=eligible_ids,
                    n_results=15,
                    chroma_where=None,
                    use_reranker=True,
                )
                cands = self._apply_roll_forward_precedence(cands, rolled_by_prod, query=q_text)
            return check_corpus_entity_grounding(
                q_text,
                cands[:5],
                eligible_vocab,
                corpus_chunk_texts=eligible_texts,
                corpus_segments=self._corpus_segments,
                alias_vocab=alias_vocab,
            )

        ooc_entity = _check_single_query(query, precomputed=active_candidates)
        if ooc_entity is None:
            return None

        # Composite multi-clause queries (e.g., Account MCP + RAG policy) can crowd one clause's product out of top-4;
        # confirm OOC at sub-clause granularity before blocking.
        sub_clauses = [
            p.strip()
            for p in re.split(r"\b(?:and|also|plus)\b|[;?]", query, flags=re.IGNORECASE)
            if len(p.strip().split()) >= 2
        ]
        if len(sub_clauses) >= 2:
            for sub_q in sub_clauses:
                sub_ooc = _check_single_query(sub_q)
                if sub_ooc is not None:
                    return sub_ooc
            return None

        return ooc_entity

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

        explicit_date: date | None = None
        if as_of_date is not None and as_of_date.strip():
            explicit_date = parse_iso_date(as_of_date)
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
        is_historical_or_future = ref_date != today
        has_point_in_time_bound = (explicit_date is not None or inferred_date is not None) and not is_version_diff
        ref_date_str = ref_date.strftime("%Y-%m-%d")

        compared_products = self._detect_compared_products(query)
        is_comparison = bool(_COMPARISON_RE.search(query)) or len(compared_products) >= 2
        cat_filter = category.strip().lower() if category else None
        chroma_where = {"product_category": cat_filter} if cat_filter else None
        max_version_diff_date = (
            extract_version_diff_upper_date(query, today=today) if is_version_diff else None
        )
        if explicit_date is not None and is_version_diff:
            max_version_diff_date = (
                min(explicit_date, max_version_diff_date)
                if max_version_diff_date is not None
                else explicit_date
            )
        max_version_diff_year = (
            max_version_diff_date.year if max_version_diff_date is not None else None
        )

        eligible_ids, inactive_ids, rolled_by_prod = self._partition_temporal_ids(
            cat_filter=cat_filter,
            ref_date=ref_date,
            today=today,
            include_inactive=include_inactive or is_version_diff,
            is_historical_or_future=is_historical_or_future,
            has_point_in_time_bound=has_point_in_time_bound,
            max_version_diff_year=max_version_diff_year,
            max_version_diff_date=max_version_diff_date,
        )

        active_candidates = self._hybrid_search(
            query,
            allowed_ids=eligible_ids,
            n_results=max(top_k * 3, 20),
            chroma_where=chroma_where,
            use_reranker=True,
        )
        active_candidates = self._apply_roll_forward_precedence(
            active_candidates, rolled_by_prod, query=query
        )
        active_candidates = self._apply_personalization_and_comparison(
            query,
            active_candidates,
            eligible_ids=eligible_ids,
            cat_filter=cat_filter,
            is_comparison=is_comparison,
            compared_products=compared_products,
            customer_segment=customer_segment,
            card_tiers=card_tiers,
        )

        inactive_candidates = self._hybrid_search(
            query,
            allowed_ids=inactive_ids,
            n_results=8,
            chroma_where=chroma_where,
            use_reranker=False,
        )

        conflict_or_expired = self._check_conflict_and_expired_abstentions(
            query=query,
            active_candidates=active_candidates,
            inactive_candidates=inactive_candidates,
            ref_date=ref_date,
            ref_date_str=ref_date_str,
            is_historical_or_future=is_historical_or_future,
            is_version_diff=is_version_diff,
            is_comparison=is_comparison,
            started=started,
        )
        if conflict_or_expired is not None:
            return conflict_or_expired

        best_active = active_candidates[0] if active_candidates else None
        best_inactive = inactive_candidates[0] if inactive_candidates else None
        multi_product_comparison = is_comparison and len(compared_products) >= 2
        strong_bm25_rescue = (
            best_active is not None and best_active.bm25_score >= 0.65 and best_active.dense_score >= 0.25
        )
        exact_phrase_rescue = (
            best_active is not None and best_active.bm25_score >= 0.95 and best_active.dense_score >= 0.50
        )
        best_ce_logit = max(
            (c.rerank_score for c in active_candidates[:3] if c.rerank_score is not None),
            default=None,
        )
        strong_ce_rescue = (
            best_active is not None
            and best_ce_logit is not None
            and best_ce_logit >= -2.5
            and best_active.bm25_score >= 0.55
            and best_active.dense_score >= 0.25
        )
        valid_conv_rescue = (
            best_active is not None
            and best_active.dense_score >= 0.43
            and best_active.bm25_score >= 0.60
            and (best_ce_logit is None or best_ce_logit >= -4.8)
        )
        comparison_ce_rejected = (
            multi_product_comparison
            and best_active is not None
            and best_ce_logit is not None
            and best_ce_logit < -4.5
            and best_active.bm25_score < 0.70
        )
        reranker_rejected = comparison_ce_rejected or (
            not multi_product_comparison
            and not exact_phrase_rescue
            and not valid_conv_rescue
            and best_active is not None
            and best_ce_logit is not None
            and best_ce_logit < settings.rag_reranker_min_logit
            and best_active.dense_score < 0.62
        )
        effective_active_threshold = (
            0.36
            if multi_product_comparison
            else (0.45 if valid_conv_rescue else self.ACTIVE_RELEVANCE_THRESHOLD)
        )
        below_threshold = (
            best_active is None
            or (best_active.score < effective_active_threshold and not strong_ce_rescue)
            or (
                best_active.dense_score < self.DENSE_FLOOR_THRESHOLD
                and not strong_bm25_rescue
                and not strong_ce_rescue
            )
            or reranker_rejected
        )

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
                alias_vocab=self._build_alias_vocab(eligible_vocab),
            )

        expired_bm25_floor = 0.15 if self._cached_count <= 5 else 0.30
        if below_threshold or ungrounded_entity is not None:
            obsolete_fallback = (
                [best_inactive]
                if (
                    not is_version_diff
                    and ungrounded_entity is None
                    and best_inactive is not None
                    and best_inactive.validity_status == "EXPIRED"
                    and best_inactive.dense_score >= 0.50
                    and best_inactive.bm25_score >= expired_bm25_floor
                    and best_inactive.score >= self.INACTIVE_MATCH_THRESHOLD
                    and (parse_iso_date(best_inactive.expiry_date) is None or ref_date > parse_iso_date(best_inactive.expiry_date))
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

        assert best_active is not None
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

        superseded_chunks = [c for c in inactive_candidates if c.validity_status == "SUPERSEDED"]
        upcoming_chunks = [c for c in inactive_candidates if c.validity_status == "UPCOMING"]
        superseded_notice, relevant_superseded = self._build_temporal_notice(
            selected=selected,
            superseded_chunks=superseded_chunks,
            upcoming_chunks=upcoming_chunks,
            ref_date=ref_date,
            today=today,
            ref_date_str=ref_date_str,
            is_historical_or_future=is_historical_or_future,
        )

        return RetrievalResult(
            query=query,
            chunks=selected,
            obsolete_chunks=relevant_superseded,
            abstain=False,
            abstain_reason=None,
            superseded_notice=superseded_notice,
            conflict_detected=False,
            is_comparison=is_comparison,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            as_of_date=ref_date_str,
        )
