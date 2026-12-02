"""Multi-format banking corpus ingestion, token-aware chunking, and persistent Chroma sync."""

import hashlib
import json
import re
import shutil
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import chromadb
import yaml
from bs4 import BeautifulSoup, Tag
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from pypdf import PdfReader

from shared.config import settings
from shared.security import get_logger

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

logger = get_logger("rag_ingest")

_EMBEDDER_CACHE: dict[str, Any] = {}
_EMBEDDER_LOCK = threading.Lock()

_FRONTMATTER_RE = re.compile(r"^\ufeff?---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_TXT_HEADER_LINE_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(.*)$")
_PDF_ARTIFACT_LINE_RE = re.compile(
    r"(?i)^("
    r"horizon\s+sandbox\s+bank\s*[-|].*(official\s+public\s+brochure|page\s+\d+\s+of\s+\d+)"
    r"|page\s+\d+\s*(of\s+\d+)?$"
    r"|confidential.*sandbox"
    r")"
)
_COMPOUND_HYPHEN_PREFIXES: frozenset[str] = frozenset(
    {
        "non", "co", "pre", "re", "self", "multi", "auto", "cross", "short", "long",
        "low", "high", "real", "well", "anti", "sub", "inter", "over", "under",
        "in", "out", "zero", "same", "two", "one", "full", "half", "tax", "fee", "e",
        "side", "point", "day", "year", "month", "tap", "sign", "large",
    }
)
_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".md", ".html", ".htm", ".txt", ".pdf"})
_MANIFEST_FILENAME = ".corpus_manifest.json"
_MAX_EMBEDDER_TOKENS = 240  # Strict safety margin below all-MiniLM-L6-v2's 256-token limit


def get_sentence_transformer(model_name: str | None = None) -> "SentenceTransformer":
    """Thread-safe cached loader for the local sentence-transformers embedding model."""
    target = model_name or settings.embedding_model
    with _EMBEDDER_LOCK:
        if target not in _EMBEDDER_CACHE:
            from sentence_transformers import SentenceTransformer

            logger.info("Loading local sentence-transformers embedding model: %s", target)
            try:
                _EMBEDDER_CACHE[target] = SentenceTransformer(target, local_files_only=True)
            except Exception:
                _EMBEDDER_CACHE[target] = SentenceTransformer(target)
        return _EMBEDDER_CACHE[target]


def _count_tokens(text: str) -> int:
    """Count exact WordPiece tokens using the active embedder tokenizer without sequence-length warnings."""
    model = get_sentence_transformer()
    tokenizer = getattr(model, "tokenizer", None)
    if tokenizer is not None:
        return len(tokenizer.tokenize(text)) + 2
    return max(1, len(text.split()) * 4 // 3)


class LocalSentenceTransformerEmbeddingFunction(EmbeddingFunction[Documents]):
    """Chroma embedding function backed by a local sentence-transformers model with batching."""

    def __init__(self, model_name: str | None = None, batch_size: int = 32) -> None:
        self._model_name = model_name or settings.embedding_model
        self._batch_size = max(1, batch_size)

    @staticmethod
    def name() -> str:
        return "local_sentence_transformer"

    def get_config(self) -> dict[str, Any]:
        return {"model_name": self._model_name, "batch_size": self._batch_size}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> "LocalSentenceTransformerEmbeddingFunction":
        return LocalSentenceTransformerEmbeddingFunction(
            model_name=config.get("model_name"),
            batch_size=int(config.get("batch_size", 32)),
        )

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002
        texts = list(input)
        if not texts:
            return []
        try:
            model = get_sentence_transformer(self._model_name)
            vectors = model.encode(
                texts,
                batch_size=self._batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            return [vec.tolist() for vec in vectors]
        except Exception as exc:
            logger.error("Embedding generation failed for %d texts: %s", len(texts), exc)
            raise RuntimeError(f"Local embedding failed: {exc}") from exc


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    text: str
    metadata: dict[str, Any]


def compute_file_hash(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a corpus file for idempotent sync."""
    return hashlib.sha256(file_path.read_bytes()).hexdigest()


def _default_meta(filename: str) -> dict[str, str]:
    stem = Path(filename).stem
    return {
        "document_id": stem.upper(),
        "source": filename,
        "version": "1.0",
        "effective_date": "2026-01-01",
        "expiry_date": "",
        "validity_status": "ACTIVE",
        "product_name": stem.replace("_", " ").title(),
        "product_category": "policy",
        "segment": "All",
        "superseded_by": "",
        "conflict_group": "",
    }


def _stringify_meta_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, list):
        return ",".join(str(item).strip() for item in value if str(item).strip())
    return str(value).strip()


def _parse_markdown_frontmatter(raw_text: str, filename: str) -> tuple[dict[str, str], str]:
    meta = _default_meta(filename)
    match = _FRONTMATTER_RE.match(raw_text)
    body = raw_text.lstrip("\ufeff")
    if match:
        body = raw_text[match.end() :]
        try:
            loaded = yaml.safe_load(match.group(1))
            if isinstance(loaded, dict):
                for key, val in loaded.items():
                    meta[str(key).strip()] = _stringify_meta_value(val)
        except yaml.YAMLError as exc:
            logger.warning("Malformed YAML frontmatter in %s: %s", filename, exc)
    return meta, body.strip()


def _parse_txt_document(raw_text: str, filename: str) -> tuple[dict[str, str], list[tuple[str, int, str]]]:
    """Parse plain-text policy files supporting optional leading `key: value` metadata headers."""
    meta = _default_meta(filename)
    lines = raw_text.lstrip("\ufeff").splitlines()
    body_start = 0

    # Parse optional leading key: value header block before first blank line
    header_hits = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            if header_hits > 0:
                body_start = idx + 1
            break
        m = _TXT_HEADER_LINE_RE.match(stripped)
        if m and m.group(1).lower() in meta:
            meta[m.group(1).lower()] = m.group(2).strip().strip('"').strip("'")
            header_hits += 1
        else:
            body_start = 0
            break

    body_text = "\n".join(lines[body_start:]).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_text) if p.strip()]
    sections: list[tuple[str, int, str]] = []
    for para in paragraphs:
        para_lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if len(para_lines) >= 2 and len(para_lines[0]) <= 90 and not para_lines[0].endswith("."):
            sections.append((para_lines[0], 0, "\n".join(para_lines[1:])))
        else:
            sections.append((meta["product_name"], 0, "\n".join(para_lines)))
    return meta, sections


def _split_markdown_sections(body: str) -> list[tuple[str, int, str]]:
    """Split markdown body on `## ` and `### ` headings; page is 0 (pageless)."""
    lines = body.splitlines()
    sections: list[tuple[str, int, str]] = []
    h2_title = "Overview"
    current_title = "Overview"
    current_lines: list[str] = []

    def _flush() -> None:
        if current_lines:
            content = "\n".join(current_lines).strip()
            if content:
                sections.append((current_title, 0, content))

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            _flush()
            h2_title = stripped[3:].strip()
            current_title = h2_title
            current_lines = []
        elif stripped.startswith("### "):
            _flush()
            sub = stripped[4:].strip()
            current_title = f"{h2_title} — {sub}" if h2_title != "Overview" else sub
            current_lines = []
        elif stripped.startswith("# "):
            if not current_lines and current_title == "Overview":
                h2_title = stripped[2:].strip()
                current_title = h2_title
        else:
            current_lines.append(line)

    _flush()
    return sections


def _render_html_table(table: Tag) -> str:
    """Convert an HTML <table> into compact, atomic Markdown-style pipe rows."""
    rows_out: list[str] = []
    for tr in table.find_all("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
        if any(cells):
            rows_out.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows_out)


def _extract_html_section_text(section_tag: Tag) -> str:
    """Preserve paragraphs, lists, definition lists, divs, and tables without dropping or duplicating."""
    blocks: list[str] = []
    seen_texts: set[str] = set()

    for child in section_tag.children:
        if not isinstance(child, Tag):
            continue
        tag_name = child.name.lower()
        if tag_name == "table":
            rendered = _render_html_table(child)
            if rendered and rendered not in seen_texts:
                blocks.append(rendered)
                seen_texts.add(rendered)
        elif tag_name in {"ul", "ol"}:
            for li in child.find_all("li", recursive=False):
                txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
                if txt and txt not in seen_texts:
                    blocks.append(f"- {txt}")
                    seen_texts.add(txt)
        elif tag_name == "dl":
            terms = child.find_all(["dt", "dd"], recursive=False)
            idx = 0
            while idx < len(terms):
                if terms[idx].name == "dt" and idx + 1 < len(terms) and terms[idx + 1].name == "dd":
                    pair = f"- {terms[idx].get_text(' ', strip=True)}: {terms[idx + 1].get_text(' ', strip=True)}"
                    blocks.append(pair)
                    idx += 2
                else:
                    txt = terms[idx].get_text(" ", strip=True)
                    if txt:
                        blocks.append(txt)
                    idx += 1
        elif tag_name in {"p", "div", "blockquote"}:
            nested_table = child.find("table")
            if nested_table is not None:
                rendered = _render_html_table(nested_table)
                if rendered and rendered not in seen_texts:
                    blocks.append(rendered)
                    seen_texts.add(rendered)
            txt = re.sub(r"\s+", " ", child.get_text(" ", strip=True)).strip()
            if txt and txt not in seen_texts and nested_table is None:
                blocks.append(txt)
                seen_texts.add(txt)

    if not blocks:
        fallback = re.sub(r"\s+", " ", section_tag.get_text(" ", strip=True)).strip()
        return fallback
    return "\n".join(blocks).strip()


def _parse_html_document(raw_html: str, filename: str) -> tuple[dict[str, str], list[tuple[str, int, str]]]:
    soup = BeautifulSoup(raw_html, "html.parser")
    meta = _default_meta(filename)
    for tag in soup.find_all("meta"):
        name = tag.get("name")
        content = tag.get("content")
        if name and content is not None:
            meta[str(name).strip()] = str(content).strip()

    for noise in soup(["script", "style", "nav", "footer"]):
        noise.decompose()

    sections: list[tuple[str, int, str]] = []
    section_tags = soup.find_all("section")
    if section_tags:
        for idx, sec in enumerate(section_tags):
            heading = sec.find(["h2", "h3", "h1"])
            title = heading.get_text(" ", strip=True) if heading else f"Section {idx + 1}"
            if heading:
                heading.extract()
            text = _extract_html_section_text(sec)
            if text:
                sections.append((title, 0, text))
    else:
        cleaned = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
        if cleaned:
            sections.append(("Overview", 0, cleaned))

    return meta, sections


def _unwrap_soft_hyphens(raw_text: str) -> str:
    """Join wrapped word syllables while preserving genuine compound hyphenated prefixes."""

    def _repl(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if left.lower() in _COMPOUND_HYPHEN_PREFIXES:
            return f"{left}-{right}"
        return f"{left}{right}"

    return re.sub(r"([A-Za-z]+)-\s*\n\s*([a-z][A-Za-z]*)", _repl, raw_text)


def _clean_pdf_page_sections(
    raw_text: str,
    repeated_artifacts: set[str],
) -> list[tuple[str, str]]:
    """Strip PDF running headers/footers and split into one or more `(section_title, text)` pairs."""
    text = _unwrap_soft_hyphens(raw_text)
    sections: list[tuple[str, str]] = []
    current_title = "General Overview"
    current_lines: list[str] = []

    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if _PDF_ARTIFACT_LINE_RE.match(line) or line.lower() in repeated_artifacts:
            continue
        if line.lower().startswith("section:"):
            if current_lines:
                sections.append((current_title, "\n".join(current_lines).strip()))
                current_lines = []
            current_title = line.split(":", 1)[1].strip() or current_title
            continue
        current_lines.append(line)

    if current_lines:
        sections.append((current_title, "\n".join(current_lines).strip()))
    return sections


def _parse_pdf_document(file_path: Path) -> tuple[dict[str, str], list[tuple[str, int, str]]]:
    try:
        reader = PdfReader(str(file_path))
        if reader.is_encrypted:
            raise ValueError(f"PDF is encrypted and cannot be indexed: {file_path.name}")
    except Exception as exc:
        logger.error("Failed to open PDF %s: %s", file_path.name, exc)
        raise ValueError(f"Unable to parse PDF {file_path.name}: {exc}") from exc

    meta = _default_meta(file_path.name)
    pdf_meta = reader.metadata or {}
    if pdf_meta.get("/Title"):
        meta["product_name"] = str(pdf_meta.get("/Title")).strip()
    subject = str(pdf_meta.get("/Subject", "") or "")
    for pair in subject.split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            meta[k.strip()] = v.strip()

    raw_pages = [page.extract_text() or "" for page in reader.pages]

    # Detect generic repeated running headers/footers across multi-page PDFs
    edge_line_counts: Counter[str] = Counter()
    for page_text in raw_pages:
        non_empty = [re.sub(r"\s+", " ", ln).strip() for ln in page_text.splitlines() if ln.strip()]
        if non_empty:
            edge_line_counts[non_empty[0].lower()] += 1
            if len(non_empty) > 1:
                edge_line_counts[non_empty[-1].lower()] += 1
    repeated_artifacts = {
        line for line, count in edge_line_counts.items() if count >= 2 and len(line) <= 140
    }

    sections: list[tuple[str, int, str]] = []
    for page_idx, extracted in enumerate(raw_pages, start=1):
        for sec_title, cleaned in _clean_pdf_page_sections(extracted, repeated_artifacts):
            if cleaned:
                sections.append((sec_title, page_idx, cleaned))
    return meta, sections


def _split_into_atomic_units(text: str) -> list[str]:
    """Split text into atomic blocks keeping pipe-tables intact and separating bullet/sentence units."""
    lines = text.splitlines()
    units: list[str] = []
    table_buf: list[str] = []

    def _flush_table() -> None:
        if table_buf:
            units.append("\n".join(table_buf))
            table_buf.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            _flush_table()
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            table_buf.append(stripped)
            continue
        _flush_table()
        # Preserve numbered sub-headers or bullet lines intact; split long prose paragraphs on sentence boundaries
        if stripped.startswith(("-", "*", "•")) or re.match(r"^\d+\.\s+", stripped):
            units.append(stripped)
        else:
            sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9$])", stripped)
            units.extend(s.strip() for s in sentences if s.strip())

    _flush_table()
    return units


def _chunk_section_text_tokens(
    text: str,
    *,
    header_prefix: str,
    max_tokens: int = 200,
    overlap_tokens: int = 30,
) -> list[str]:
    """Token-aware chunker that guarantees `header_prefix + body <= _MAX_EMBEDDER_TOKENS` (240 < 256).

    Preserves tables atomically, splits strictly on bullet/sentence boundaries (never mid-sentence),
    and carries over active numbered subheadings across chunk boundaries so sub-context is never lost.
    """
    normalized = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not normalized:
        return []

    header_tokens = _count_tokens(header_prefix)
    body_budget = max(80, min(max_tokens, _MAX_EMBEDDER_TOKENS - header_tokens - 6))

    if _count_tokens(header_prefix + normalized) <= _MAX_EMBEDDER_TOKENS:
        return [normalized]

    units = _split_into_atomic_units(normalized)
    if not units:
        return [normalized]

    chunks: list[str] = []
    current_units: list[str] = []
    current_tokens = 0
    active_sublabel: str | None = None

    for unit in units:
        if re.match(r"^\d+\.\s+.{3,90}$", unit):
            active_sublabel = unit

        unit_tokens = _count_tokens(unit)
        # If a single unit exceeds budget, split gracefully on words while respecting budget
        if unit_tokens > body_budget:
            if current_units:
                chunks.append("\n".join(current_units).strip())
                current_units = []
                current_tokens = 0
            words = unit.split()
            buf: list[str] = []
            for word in words:
                candidate = " ".join(buf + [word])
                if buf and _count_tokens(candidate) > body_budget:
                    chunks.append(" ".join(buf))
                    buf = [word]
                else:
                    buf.append(word)
            if buf:
                chunks.append(" ".join(buf))
            continue

        if current_units and (current_tokens + unit_tokens > body_budget):
            chunks.append("\n".join(current_units).strip())

            # Carry sentence/bullet-level overlap plus active numbered subheading if not already present
            overlap_buf: list[str] = []
            overlap_count = 0
            for prev in reversed(current_units):
                pt = _count_tokens(prev)
                if overlap_count + pt > overlap_tokens and overlap_buf:
                    break
                overlap_buf.insert(0, prev)
                overlap_count += pt
            if active_sublabel and active_sublabel not in overlap_buf:
                sub_t = _count_tokens(active_sublabel)
                if overlap_count + sub_t + unit_tokens <= body_budget:
                    overlap_buf.insert(0, active_sublabel)
                    overlap_count += sub_t

            current_units = overlap_buf
            current_tokens = sum(_count_tokens(u) for u in current_units)

        current_units.append(unit)
        current_tokens += unit_tokens

    if current_units:
        chunks.append("\n".join(current_units).strip())

    return chunks


def _load_file_chunks(
    file_path: Path,
    *,
    max_tokens: int = 200,
    overlap_tokens: int = 30,
    ingested_at: str | None = None,
) -> list[DocumentChunk]:
    suffix = file_path.suffix.lower()
    content_hash = compute_file_hash(file_path)
    ts = ingested_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    if suffix == ".pdf":
        meta, sections = _parse_pdf_document(file_path)
    elif suffix in {".html", ".htm"}:
        raw = file_path.read_text(encoding="utf-8")
        meta, sections = _parse_html_document(raw, file_path.name)
    elif suffix == ".txt":
        raw = file_path.read_text(encoding="utf-8")
        meta, sections = _parse_txt_document(raw, file_path.name)
    else:
        raw = file_path.read_text(encoding="utf-8")
        meta, body = _parse_markdown_frontmatter(raw, file_path.name)
        sections = _split_markdown_sections(body)

    doc_id = meta["document_id"]
    version = meta["version"]
    raw_parts: list[tuple[str, int, str, str]] = []
    for section_title, page_num, sec_text in sections:
        header_prefix = f"{meta['product_name']} ({doc_id} v{version}) — {section_title}:\n"
        for sub_text in _chunk_section_text_tokens(
            sec_text,
            header_prefix=header_prefix,
            max_tokens=max_tokens,
            overlap_tokens=overlap_tokens,
        ):
            raw_parts.append((section_title, page_num, header_prefix, sub_text))

    total_chunks = len(raw_parts)
    file_chunks: list[DocumentChunk] = []
    for idx, (section_title, page_num, header_prefix, sub_text) in enumerate(raw_parts, start=1):
        chunk_id = f"{doc_id}__v{version}__c{idx:02d}"
        contextualized_text = f"{header_prefix}{sub_text}"
        chunk_meta: dict[str, Any] = {
            "document_id": doc_id,
            "source": meta["source"],
            "version": version,
            "effective_date": meta["effective_date"],
            "expiry_date": meta.get("expiry_date", ""),
            "validity_status": meta["validity_status"].upper(),
            "section": section_title,
            "page": int(page_num),
            "product_name": meta["product_name"],
            "product_category": meta["product_category"].lower(),
            "segment": meta["segment"],
            "superseded_by": meta.get("superseded_by", ""),
            "conflict_group": meta.get("conflict_group", ""),
            "content_hash": content_hash,
            "ingested_at": ts,
            "chunk_index": idx,
            "total_chunks": total_chunks,
        }
        file_chunks.append(DocumentChunk(chunk_id=chunk_id, text=contextualized_text, metadata=chunk_meta))
    return file_chunks


def load_and_chunk_corpus(
    corpus_dir: Path | None = None,
    *,
    max_tokens: int = 200,
    overlap_tokens: int = 30,
) -> list[DocumentChunk]:
    """Load, clean, and token-aware chunk all supported documents in `corpus_dir`."""
    target_dir = corpus_dir if corpus_dir is not None else settings.resolve_path(settings.corpus_dir)
    if not target_dir.exists():
        raise FileNotFoundError(f"Corpus directory not found: {target_dir}")

    supported_files = sorted(
        p for p in target_dir.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
    )
    ingested_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_chunks: list[DocumentChunk] = []
    seen_chunk_ids: set[str] = set()

    for file_path in supported_files:
        for chunk in _load_file_chunks(
            file_path,
            max_tokens=max_tokens,
            overlap_tokens=overlap_tokens,
            ingested_at=ingested_at,
        ):
            if chunk.chunk_id in seen_chunk_ids:
                raise ValueError(
                    f"Duplicate chunk_id '{chunk.chunk_id}' detected while loading '{file_path.name}'. "
                    "Ensure each document uses a unique (document_id, version) pair."
                )
            seen_chunk_ids.add(chunk.chunk_id)
            all_chunks.append(chunk)

    return all_chunks


def _cleanup_orphaned_hnsw_dirs(target_chroma: Path) -> int:
    """Remove stale HNSW UUID segment directories not referenced by chroma.sqlite3."""
    sqlite_file = target_chroma / "chroma.sqlite3"
    if not sqlite_file.exists():
        return 0
    active_uuids: set[str] = set()
    try:
        conn = sqlite3.connect(sqlite_file, timeout=5.0)
        try:
            rows = conn.execute("SELECT id FROM segments").fetchall()
            active_uuids = {str(r[0]) for r in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return 0

    removed = 0
    uuid_dir_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    for child in target_chroma.iterdir():
        if child.is_dir() and uuid_dir_re.match(child.name) and child.name not in active_uuids:
            try:
                shutil.rmtree(child)
                removed += 1
            except OSError:
                pass
    return removed


def _compute_corpus_file_hashes(corpus_dir: Path) -> dict[str, str]:
    if not corpus_dir.exists():
        return {}
    return {
        p.name: compute_file_hash(p)
        for p in sorted(corpus_dir.iterdir())
        if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
    }


def needs_reingest(corpus_dir: Path | None = None, chroma_path: Path | None = None) -> bool:
    """Return True if the vector index is missing or any corpus file was added, modified, or deleted."""
    target_dir = corpus_dir if corpus_dir is not None else settings.resolve_path(settings.corpus_dir)
    target_chroma = chroma_path if chroma_path is not None else settings.resolve_path(settings.chroma_path)
    manifest_path = target_chroma / _MANIFEST_FILENAME
    if not target_chroma.exists() or not manifest_path.exists():
        return True
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    current_hashes = _compute_corpus_file_hashes(target_dir)
    return manifest.get("file_hashes") != current_hashes


def delete_document(
    document_id: str,
    *,
    chroma_path: Path | None = None,
    collection_name: str = "banking_knowledge_base",
) -> int:
    """Delete all indexed chunks belonging to `document_id` and return deleted count."""
    target_chroma = chroma_path if chroma_path is not None else settings.resolve_path(settings.chroma_path)
    client = chromadb.PersistentClient(path=str(target_chroma))
    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=LocalSentenceTransformerEmbeddingFunction(),
        metadata={"hnsw:space": "cosine"},
    )
    existing = collection.get(where={"document_id": document_id}, include=[])
    ids = list(existing.get("ids") or [])
    if ids:
        collection.delete(ids=ids)
    return len(ids)


def _upsert_in_batches(
    collection: Any,
    chunks: list[DocumentChunk],
    *,
    batch_size: int = 64,
) -> None:
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start : start + batch_size]
        collection.upsert(
            ids=[c.chunk_id for c in batch],
            documents=[c.text for c in batch],
            metadatas=[c.metadata for c in batch],
        )


def ingest_corpus(
    corpus_dir: Path | None = None,
    chroma_path: Path | None = None,
    collection_name: str = "banking_knowledge_base",
    reset: bool = True,
) -> dict[str, Any]:
    """Ingest or incrementally sync the banking corpus into persistent ChromaDB."""
    target_dir = corpus_dir if corpus_dir is not None else settings.resolve_path(settings.corpus_dir)
    target_chroma = chroma_path if chroma_path is not None else settings.resolve_path(settings.chroma_path)
    target_chroma.mkdir(parents=True, exist_ok=True)

    chunks = load_and_chunk_corpus(target_dir)
    if not chunks:
        raise ValueError("No chunks produced from corpus directory.")

    client = chromadb.PersistentClient(path=str(target_chroma))
    embed_fn = LocalSentenceTransformerEmbeddingFunction()

    if reset:
        existing_names = {c.name for c in client.list_collections()}
        if collection_name in existing_names:
            client.delete_collection(name=collection_name)

    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=embed_fn,
        metadata={"hnsw:space": "cosine"},
    )

    deleted_stale = 0
    upserted_count = 0

    if reset:
        _upsert_in_batches(collection, chunks)
        upserted_count = len(chunks)
    else:
        # Incremental sync: delete orphaned IDs and upsert only changed/new chunks
        existing = collection.get(include=["metadatas"])
        existing_ids = list(existing.get("ids") or [])
        existing_metas = list(existing.get("metadatas") or [])
        existing_hash_by_id = {
            cid: str((meta or {}).get("content_hash", ""))
            for cid, meta in zip(existing_ids, existing_metas, strict=False)
        }
        desired_ids = {c.chunk_id for c in chunks}
        stale_ids = [cid for cid in existing_ids if cid not in desired_ids]
        if stale_ids:
            collection.delete(ids=stale_ids)
            deleted_stale = len(stale_ids)

        changed_chunks = [
            c for c in chunks if existing_hash_by_id.get(c.chunk_id) != c.metadata["content_hash"]
        ]
        if changed_chunks:
            _upsert_in_batches(collection, changed_chunks)
            upserted_count = len(changed_chunks)

    orphans_removed = _cleanup_orphaned_hnsw_dirs(target_chroma)

    manifest = {
        "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "collection_name": collection_name,
        "embedding_model": settings.embedding_model,
        "file_hashes": _compute_corpus_file_hashes(target_dir),
        "total_chunks": len(chunks),
    }
    (target_chroma / _MANIFEST_FILENAME).write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )

    by_category = Counter(c.metadata["product_category"] for c in chunks)
    by_status = Counter(c.metadata["validity_status"] for c in chunks)
    unique_docs = sorted({c.metadata["document_id"] for c in chunks})

    summary = {
        "chroma_path": str(target_chroma),
        "collection_name": collection_name,
        "total_documents": len(unique_docs),
        "total_chunks": len(chunks),
        "upserted_chunks": upserted_count,
        "deleted_stale_chunks": deleted_stale,
        "orphaned_hnsw_dirs_removed": orphans_removed,
        "by_category": dict(by_category),
        "by_validity_status": dict(by_status),
        "document_ids": unique_docs,
    }
    logger.info(
        "Ingested %d documents (%d chunks; upserted=%d, stale_deleted=%d, orphan_dirs_cleaned=%d) at %s",
        summary["total_documents"],
        summary["total_chunks"],
        upserted_count,
        deleted_stale,
        orphans_removed,
        target_chroma,
    )
    return summary


if __name__ == "__main__":
    result = ingest_corpus(reset=True)
    print(f"Ingested {result['total_documents']} documents ({result['total_chunks']} chunks).")
    print(f"Categories: {result['by_category']}")
    print(f"Validity statuses: {result['by_validity_status']}")
    print(f"Cleaned orphaned HNSW dirs: {result['orphaned_hnsw_dirs_removed']}")
