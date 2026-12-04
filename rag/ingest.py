"""Multi-format banking corpus ingestion, token-aware chunking, and persistent Chroma sync."""

import gc
import hashlib
import json
import logging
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
from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from pypdf import PdfReader

from rag.temporal import ALLOWED_VALIDITY_STATUSES, parse_iso_date
from shared.config import settings
from shared.security import CANONICAL_DOC_VERSION_RE, get_logger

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
        "non", "co", "pre", "post", "re", "self", "multi", "semi", "auto", "cross",
        "short", "long", "low", "high", "real", "well", "anti", "sub", "inter",
        "over", "under", "in", "out", "on", "off", "up", "by", "zero", "same",
        "one", "two", "three", "four", "five", "six", "ten", "full", "half",
        "tax", "fee", "free", "risk", "time", "fixed", "cash", "wire", "card",
        "loan", "bank", "rate", "late", "lost", "past", "due", "e", "side",
        "point", "day", "year", "month", "tap", "sign", "large", "third",
        "interest", "safe", "mid", "top", "end",
    }
)
_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".md", ".html", ".htm", ".txt", ".pdf"})
_MANIFEST_FILENAME = ".corpus_manifest.json"
_MAX_EMBEDDER_TOKENS = 240  # Strict safety margin below all-MiniLM-L6-v2's 256-token limit
CHUNKER_VERSION = "v2.4"


def get_sentence_transformer(model_name: str | None = None) -> "SentenceTransformer":
    """Thread-safe cached loader for the local sentence-transformers embedding model."""
    target = model_name or settings.embedding_model
    with _EMBEDDER_LOCK:
        if target not in _EMBEDDER_CACHE:
            from sentence_transformers import SentenceTransformer

            # Silence noisy HF sequence-length advisory logs during pre-chunk token measurement
            logging.getLogger("transformers.tokenization_utils_base").setLevel(logging.ERROR)
            logger.info("Loading local sentence-transformers embedding model: %s", target)
            try:
                _EMBEDDER_CACHE[target] = SentenceTransformer(target, local_files_only=True)
            except Exception:
                _EMBEDDER_CACHE[target] = SentenceTransformer(target)
        return _EMBEDDER_CACHE[target]


def _count_tokens(text: str) -> int:
    """Count exact untruncated WordPiece tokens using the active embedder tokenizer without warnings."""
    if not text:
        return 0
    model = get_sentence_transformer()
    tokenizer = getattr(model, "tokenizer", None)
    if tokenizer is not None:
        return len(tokenizer.encode(text, add_special_tokens=True, truncation=False))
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
        "document_id": "",
        "source": filename,
        "version": "",
        "effective_date": "",
        "expiry_date": "",
        "validity_status": "",
        "product_name": stem.replace("_", " ").title(),
        "product_category": "policy",
        "segment": "All",
        "superseded_by": "",
        "conflict_group": "",
        "amends_topics": "",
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
        except (yaml.YAMLError, ValueError) as exc:
            raise ValueError(f"Malformed Markdown YAML frontmatter in {filename} (check effective_date/expiry_date): {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"Malformed Markdown YAML frontmatter in {filename}: expected mapping")
        for key, val in loaded.items():
            meta[str(key).strip().lower()] = _stringify_meta_value(val)
    return meta, body.strip()


def _parse_txt_document(raw_text: str, filename: str) -> tuple[dict[str, str], list[tuple[str, int, str]]]:
    """Parse plain-text policy files supporting optional leading `key: value` metadata headers."""
    meta = _default_meta(filename)
    lines = raw_text.lstrip("\ufeff").splitlines()
    body_start = 0

    # Parse optional leading key: value header block before first blank line.
    # Tolerate unknown metadata keys inside the block as long as >=1 canonical key is present.
    header_hits = 0
    all_header_like = True
    candidate_end = 0
    parsed_known: dict[str, str] = {}
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            candidate_end = idx + 1
            break
        m = _TXT_HEADER_LINE_RE.match(stripped)
        if m:
            key_lower = m.group(1).lower()
            if key_lower in meta:
                parsed_known[key_lower] = m.group(2).strip().strip('"').strip("'")
                header_hits += 1
        else:
            all_header_like = False
            break
    else:
        candidate_end = len(lines)

    # Require explicit metadata block markers (`document_id` or >=2 canonical keys) so ordinary body prose
    # with an accidental single `Source:` line is never misparsed as a metadata header.
    if all_header_like and ("document_id" in parsed_known or header_hits >= 2):
        meta.update(parsed_known)
        body_start = candidate_end

    body_text = "\n".join(lines[body_start:]).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_text) if p.strip()]
    sections: list[tuple[str, int, str]] = []
    for para in paragraphs:
        para_lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if (
            len(para_lines) >= 2
            and len(para_lines[0]) <= 90
            and not para_lines[0].endswith((".", "!", "?"))
            and (para_lines[1][0].isupper() or para_lines[1].startswith(("-", "*", "•")) or para_lines[1][0].isdigit())
        ):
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
    """Preserve paragraphs, lists, definition lists, nested divs, and all tables without dropping content."""
    blocks: list[str] = []
    seen_texts: set[str] = set()

    def _emit(block: str) -> None:
        cleaned = block.strip()
        if cleaned and cleaned not in seen_texts:
            blocks.append(cleaned)
            seen_texts.add(cleaned)

    def _walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                raw_str = re.sub(r"\s+", " ", str(child)).strip()
                if raw_str:
                    _emit(raw_str)
                continue
            if not isinstance(child, Tag):
                continue
            tag_name = child.name.lower()
            if tag_name == "table":
                _emit(_render_html_table(child))
            elif tag_name in {"ul", "ol"}:
                for li in child.find_all("li", recursive=False):
                    txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
                    if txt:
                        _emit(f"- {txt}")
            elif tag_name == "dl":
                terms = child.find_all(["dt", "dd"], recursive=False)
                idx = 0
                while idx < len(terms):
                    if terms[idx].name == "dt" and idx + 1 < len(terms) and terms[idx + 1].name == "dd":
                        _emit(
                            f"- {terms[idx].get_text(' ', strip=True)}: "
                            f"{terms[idx + 1].get_text(' ', strip=True)}"
                        )
                        idx += 2
                    else:
                        _emit(terms[idx].get_text(" ", strip=True))
                        idx += 1
            elif tag_name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                _emit(re.sub(r"\s+", " ", child.get_text(" ", strip=True)))
            elif tag_name in {"div", "article", "main", "body", "section"}:
                has_block_children = any(
                    isinstance(gc, Tag)
                    and gc.name.lower()
                    in {"p", "div", "table", "ul", "ol", "dl", "blockquote", "pre", "article", "section", "h1", "h2", "h3", "h4", "h5", "h6"}
                    for gc in child.children
                )
                if has_block_children:
                    _walk(child)
                else:
                    _emit(re.sub(r"\s+", " ", child.get_text(" ", strip=True)))
            elif tag_name == "pre":
                pre_txt = child.get_text().strip()
                if pre_txt:
                    _emit(pre_txt)
            elif tag_name in {"p", "blockquote", "span", "strong", "em", "code", "b", "i"}:
                nested_tables = child.find_all("table")
                if nested_tables:
                    for tbl in nested_tables:
                        _emit(_render_html_table(tbl))
                else:
                    _emit(re.sub(r"\s+", " ", child.get_text(" ", strip=True)))

    _walk(section_tag)
    if not blocks:
        return re.sub(r"\s+", " ", section_tag.get_text(" ", strip=True)).strip()
    return "\n".join(blocks).strip()


def _parse_html_document(raw_html: str, filename: str) -> tuple[dict[str, str], list[tuple[str, int, str]]]:
    soup = BeautifulSoup(raw_html, "html.parser")
    meta = _default_meta(filename)
    for tag in soup.find_all("meta"):
        name = tag.get("name")
        content = tag.get("content")
        if name and content is not None:
            meta[str(name).strip().lower()] = str(content).strip()

    for noise in soup(["script", "style", "nav", "footer"]):
        noise.decompose()

    sections: list[tuple[str, int, str]] = []
    # Process only top-level <section> tags so nested <section> blocks are never duplicated
    section_tags = [sec for sec in soup.find_all("section") if sec.find_parent("section") is None]
    if section_tags:
        for idx, sec in enumerate(section_tags):
            heading = sec.find(["h2", "h3", "h1"])
            title = heading.get_text(" ", strip=True) if heading else f"Section {idx + 1}"
            if heading:
                heading.extract()
            text = _extract_html_section_text(sec)
            if text:
                sections.append((title, 0, text))
            sec.decompose()
        # Preserve any substantial body content located outside <section> tags (ignoring standalone page <h1> banners)
        body_root = soup.body if soup.body is not None else soup
        for h in body_root.find_all(["h1"]):
            if not sections:
                break
            h.decompose()
        remainder_text = _extract_html_section_text(body_root)
        if remainder_text:
            sections.insert(0, ("Overview", 0, remainder_text))
    else:
        body_root = soup.body if soup.body is not None else soup
        heading = body_root.find(["h1", "h2"])
        title = heading.get_text(" ", strip=True) if heading else "Overview"
        if heading:
            heading.extract()
        cleaned = _extract_html_section_text(body_root)
        if cleaned:
            sections.append((title, 0, cleaned))

    return meta, sections


def _unwrap_soft_hyphens(raw_text: str) -> str:
    """Join wrapped word syllables while preserving genuine compound hyphenated prefixes."""

    def _repl(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if left.lower() in _COMPOUND_HYPHEN_PREFIXES:
            return f"{left}-{right}"
        return f"{left}{right}"

    return re.sub(r"([A-Za-z]+)-\s*\n\s*([a-z][A-Za-z]*)", _repl, raw_text)


_PDF_BLOCK_START_RE = re.compile(r"^(?:[-*•]\s+|\d+\.\s+|Q:\s*|A:\s*|Section:\s*)", re.IGNORECASE)
_PDF_ALLCAPS_HEADING_RE = re.compile(r"^[A-Z][A-Z0-9 &/-]{5,65}$")


def _clean_pdf_page_sections(
    raw_text: str,
    repeated_artifacts: set[str],
) -> list[tuple[str, str]]:
    """Strip PDF running headers/footers, unwrap wrapped bullets/sentences, and split sections."""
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
        if _PDF_ALLCAPS_HEADING_RE.match(line) and " " in line and not line.endswith(":"):
            if current_lines:
                sections.append((current_title, "\n".join(current_lines).strip()))
                current_lines = []
            current_title = line.title()
            continue

        # Join soft-wrapped PDF continuation lines so bullets and Q/A items never split mid-sentence
        is_new_block = bool(_PDF_BLOCK_START_RE.match(line))
        if (
            current_lines
            and not is_new_block
            and not current_lines[-1].endswith((".", "?", "!", ":"))
        ):
            current_lines[-1] = f"{current_lines[-1]} {line}"
        else:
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
            meta[k.strip().lower()] = v.strip()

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


def _split_oversized_table(table_text: str, body_budget: int) -> list[str]:
    """Split a large Markdown pipe-table strictly on complete row boundaries, repeating the header row."""
    rows = [ln.strip() for ln in table_text.splitlines() if ln.strip()]
    if len(rows) <= 2:
        return [table_text]

    header_rows = [rows[0]]
    data_start = 1
    if len(rows) > 1 and re.fullmatch(r"\|[\s:|-]+\|", rows[1]):
        header_rows.append(rows[1])
        data_start = 2

    header_block = "\n".join(header_rows)
    out: list[str] = []
    cur_rows = list(header_rows)
    for row in rows[data_start:]:
        candidate = "\n".join(cur_rows + [row])
        if len(cur_rows) > len(header_rows) and _count_tokens(candidate) > body_budget:
            out.append("\n".join(cur_rows))
            cur_rows = list(header_rows) + [row]
        else:
            cur_rows.append(row)
    if len(cur_rows) > len(header_rows) or not out:
        out.append("\n".join(cur_rows) if cur_rows else header_block)
    return out


def _cap_header_prefix(header_prefix: str, max_header_tokens: int = 80) -> str:
    """Truncate an oversized contextual header down to `<= max_header_tokens` cleanly."""
    if _count_tokens(header_prefix) <= max_header_tokens:
        return header_prefix
    target_limit = min(78, max_header_tokens)
    core = header_prefix.rstrip()
    if core.endswith(":"):
        core = core[:-1].rstrip()
    lo, hi = 0, len(core)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = (core[:mid].rstrip() + "...\n") if mid > 0 else "...\n"
        if _count_tokens(candidate) <= target_limit:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best == 0:
        cand = "...\n"
        return cand if _count_tokens(cand) <= max_header_tokens else ""
    return core[:best].rstrip() + "...\n"


def _split_long_word_by_tokens(
    word: str,
    *,
    header_prefix: str,
    max_total_tokens: int,
) -> list[str]:
    """Binary-search character slices so even unbroken non-whitespace words fit within `max_total_tokens`."""
    pieces: list[str] = []
    remaining = word
    while remaining:
        if _count_tokens(header_prefix + remaining) <= max_total_tokens:
            pieces.append(remaining)
            break
        lo, hi = 1, len(remaining)
        best = 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if _count_tokens(header_prefix + remaining[:mid]) <= max_total_tokens:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        pieces.append(remaining[:best])
        remaining = remaining[best:]
    return pieces


def _hard_cap_chunk(text: str, *, header_prefix: str, max_total_tokens: int) -> list[str]:
    """Guarantee every emitted chunk satisfies `_count_tokens(effective_header + chunk) <= max_total_tokens`."""
    effective_header = _cap_header_prefix(
        header_prefix,
        max_header_tokens=min(80, max(16, max_total_tokens // 3)),
    )
    if _count_tokens(effective_header + text) <= max_total_tokens:
        return [text]

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 1 and all(ln.strip().startswith("|") and ln.strip().endswith("|") for ln in lines):
        header_tokens = _count_tokens(effective_header)
        budget = max(48, max_total_tokens - header_tokens - 4)
        table_parts = _split_oversized_table(text, budget)
        if all(_count_tokens(effective_header + part) <= max_total_tokens for part in table_parts):
            return table_parts

    # Fall back to clean word & binary-searched character splitting so no chunk can ever exceed max_total_tokens
    raw_parts: list[str] = []
    words = text.split()
    buf: list[str] = []
    for word in words:
        candidate = " ".join(buf + [word])
        if buf and _count_tokens(effective_header + candidate) > max_total_tokens:
            raw_parts.append(" ".join(buf))
            buf = []
        if _count_tokens(effective_header + word) > max_total_tokens:
            if buf:
                raw_parts.append(" ".join(buf))
                buf = []
            raw_parts.extend(
                _split_long_word_by_tokens(
                    word,
                    header_prefix=effective_header,
                    max_total_tokens=max_total_tokens,
                )
            )
        else:
            buf.append(word)
    if buf:
        raw_parts.append(" ".join(buf))

    verified: list[str] = []
    for part in raw_parts:
        if _count_tokens(effective_header + part) <= max_total_tokens:
            verified.append(part)
        else:
            verified.extend(
                _split_long_word_by_tokens(
                    part,
                    header_prefix=effective_header,
                    max_total_tokens=max_total_tokens,
                )
            )
    return verified


def _chunk_section_text_tokens(
    text: str,
    *,
    header_prefix: str,
    max_tokens: int = 200,
    overlap_tokens: int = 30,
) -> list[str]:
    """Token-aware chunker that guarantees `header_prefix + body <= _MAX_EMBEDDER_TOKENS` (240 < 256).

    Preserves tables atomically (or splits oversized tables strictly by complete rows with repeated
    headers), splits strictly on bullet/sentence boundaries, and carries active subheadings cleanly.
    """
    normalized = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not normalized:
        return []

    header_prefix = _cap_header_prefix(header_prefix, max_header_tokens=80)
    header_tokens = _count_tokens(header_prefix)
    body_budget = max(60, min(max_tokens, _MAX_EMBEDDER_TOKENS - header_tokens - 6))
    single_chunk_limit = min(_MAX_EMBEDDER_TOKENS, header_tokens + body_budget)

    if _count_tokens(header_prefix + normalized) <= single_chunk_limit:
        return [normalized]

    units = _split_into_atomic_units(normalized)
    if not units:
        return _hard_cap_chunk(normalized, header_prefix=header_prefix, max_total_tokens=_MAX_EMBEDDER_TOKENS)

    raw_chunks: list[str] = []
    current_units: list[str] = []
    current_tokens = 0
    active_sublabel: str | None = None

    for unit in units:
        if re.match(r"^\d+\.\s+.{3,90}$", unit):
            active_sublabel = unit

        unit_tokens = _count_tokens(unit)
        if unit_tokens > body_budget:
            if current_units:
                raw_chunks.append("\n".join(current_units).strip())
                current_units = []
                current_tokens = 0
            unit_lines = [ln.strip() for ln in unit.splitlines() if ln.strip()]
            if len(unit_lines) > 1 and all(ln.startswith("|") and ln.endswith("|") for ln in unit_lines):
                raw_chunks.extend(_split_oversized_table(unit, body_budget))
            else:
                words = unit.split()
                buf: list[str] = []
                for word in words:
                    candidate = " ".join(buf + [word])
                    if buf and _count_tokens(candidate) > body_budget:
                        raw_chunks.append(" ".join(buf))
                        buf = [word]
                    else:
                        buf.append(word)
                if buf:
                    raw_chunks.append(" ".join(buf))
            continue

        if current_units and (current_tokens + unit_tokens > body_budget):
            raw_chunks.append("\n".join(current_units).strip())

            # Carry sentence/bullet-level overlap ONLY if overlap + next unit strictly fits body_budget
            overlap_buf: list[str] = []
            overlap_count = 0
            max_overlap_allowed = min(overlap_tokens, max(0, body_budget - unit_tokens))
            for prev in reversed(current_units):
                pt = _count_tokens(prev)
                if overlap_count + pt > max_overlap_allowed:
                    break
                overlap_buf.insert(0, prev)
                overlap_count += pt
            # If the previous unit was a single long bullet (> overlap_tokens), carry its trailing tail
            # within max_overlap_allowed so split sections still preserve continuity without zero overlap.
            if not overlap_buf and current_units and max_overlap_allowed >= 12:
                prev_tail = current_units[-1]
                prev_sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", prev_tail) if s.strip()]
                candidate_tail = prev_sentences[-1] if prev_sentences else ""
                if candidate_tail and _count_tokens(candidate_tail) <= max_overlap_allowed:
                    overlap_buf.append(candidate_tail)
                    overlap_count = _count_tokens(candidate_tail)
                else:
                    words = prev_tail.split()
                    tail_words: list[str] = []
                    for w in reversed(words):
                        trial = " ".join([w] + tail_words)
                        if _count_tokens(trial) > max_overlap_allowed:
                            break
                        tail_words.insert(0, w)
                    if len(tail_words) >= 4:
                        tail_txt = "..." + " ".join(tail_words)
                        if _count_tokens(tail_txt) <= max_overlap_allowed:
                            overlap_buf.append(tail_txt)
                            overlap_count = _count_tokens(tail_txt)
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
        raw_chunks.append("\n".join(current_units).strip())

    # Final hard invariant pass: guarantee EVERY emitted chunk is <= _MAX_EMBEDDER_TOKENS (240)
    verified_chunks: list[str] = []
    for chunk_body in raw_chunks:
        verified_chunks.extend(
            _hard_cap_chunk(
                chunk_body,
                header_prefix=header_prefix,
                max_total_tokens=_MAX_EMBEDDER_TOKENS,
            )
        )
    return verified_chunks


def _compute_chunk_content_hash(contextualized_text: str, metadata: dict[str, Any]) -> str:
    """Compute a deterministic content hash covering BOTH chunk text and deterministic lifecycle metadata."""
    stable_meta = {
        k: v
        for k, v in metadata.items()
        if k not in {"ingested_at", "content_hash"}
    }
    payload = json.dumps(
        {"text": contextualized_text, "metadata": stable_meta},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _validate_document_metadata(meta: dict[str, Any], source_name: str) -> None:
    """Validate required document lifecycle metadata strictly at ingest time (fail-closed)."""
    doc_id = str(meta.get("document_id", "") or "").strip()
    if not doc_id:
        raise ValueError(f"Missing required document_id in '{source_name}'.")

    version = str(meta.get("version", "") or "").strip()
    if not version or not CANONICAL_DOC_VERSION_RE.fullmatch(version):
        raise ValueError(
            f"Invalid or missing canonical version '{meta.get('version')}' in '{source_name}'; "
            "expected numeric dot-version (e.g. '1.0', '2.0', '2.1.0')."
        )
    meta["version"] = version

    status = str(meta.get("validity_status", "") or "").strip().upper()
    if status not in ALLOWED_VALIDITY_STATUSES:
        raise ValueError(
            f"Invalid validity_status '{meta.get('validity_status')}' in '{source_name}'; "
            f"expected one of {sorted(ALLOWED_VALIDITY_STATUSES)}."
        )

    eff_raw = str(meta.get("effective_date", "") or "").strip()
    eff_date = parse_iso_date(eff_raw)
    if eff_date is None:
        raise ValueError(f"Invalid effective_date '{eff_raw}' in '{source_name}'; expected YYYY-MM-DD.")

    exp_raw = str(meta.get("expiry_date", "") or "").strip()
    if exp_raw:
        exp_date = parse_iso_date(exp_raw)
        if exp_date is None:
            raise ValueError(f"Invalid expiry_date '{exp_raw}' in '{source_name}'; expected YYYY-MM-DD.")
        if exp_date < eff_date:
            raise ValueError(
                f"expiry_date ({exp_raw}) precedes effective_date ({eff_raw}) in '{source_name}'."
            )


def _load_file_chunks(
    file_path: Path,
    *,
    max_tokens: int = 200,
    overlap_tokens: int = 30,
    ingested_at: str | None = None,
    relative_source: str | None = None,
) -> list[DocumentChunk]:
    suffix = file_path.suffix.lower()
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

    _validate_document_metadata(meta, relative_source or file_path.name)
    doc_id = str(meta["document_id"]).strip()
    version = meta["version"]
    amends_topics = ",".join(
        t.strip().lower() for t in str(meta.get("amends_topics", "")).split(",") if t.strip()
    )
    raw_parts: list[tuple[str, int, str, str]] = []
    for section_title, page_num, sec_text in sections:
        raw_header = f"{meta['product_name']} ({doc_id} v{version}) — {section_title}:\n"
        header_prefix = _cap_header_prefix(raw_header, max_header_tokens=80)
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
            "source_path": relative_source or file_path.name,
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
            "amends_topics": amends_topics,
            "ingested_at": ts,
            "chunk_index": idx,
            "total_chunks": total_chunks,
        }
        chunk_meta["content_hash"] = _compute_chunk_content_hash(contextualized_text, chunk_meta)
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
        p for p in target_dir.rglob("*") if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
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
            relative_source=file_path.relative_to(target_dir).as_posix(),
        ):
            if chunk.chunk_id in seen_chunk_ids:
                raise ValueError(
                    f"Duplicate chunk_id '{chunk.chunk_id}' detected while loading '{file_path.name}'. "
                    "Ensure each document uses a unique (document_id, version) pair."
                )
            seen_chunk_ids.add(chunk.chunk_id)
            all_chunks.append(chunk)

    return all_chunks


def _release_chroma_system(target_chroma: Path) -> None:
    """Release cached ChromaDB SharedSystemClient handles so Windows releases mmap locks cleanly."""
    try:
        from chromadb.api.client import SharedSystemClient

        cache = getattr(SharedSystemClient, "_identifier_to_system", None)
        if isinstance(cache, dict):
            resolved_target = target_chroma.resolve()
            for key in list(cache.keys()):
                try:
                    key_matches = Path(str(key)).resolve() == resolved_target
                except (OSError, ValueError):
                    key_matches = False
                if key_matches:
                    system = cache.pop(key, None)
                    if system is not None and hasattr(system, "stop"):
                        try:
                            system.stop()
                        except Exception:
                            pass
    except Exception:
        pass
    gc.collect()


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
            except OSError as exc:
                logger.warning("Could not remove orphaned HNSW directory %s: %s", child.name, exc)
    return removed


def _compute_corpus_file_hashes(corpus_dir: Path) -> dict[str, str]:
    if not corpus_dir.exists():
        return {}
    return {
        p.relative_to(corpus_dir).as_posix(): compute_file_hash(p)
        for p in sorted(corpus_dir.rglob("*"))
        if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
    }


def needs_reingest(corpus_dir: Path | None = None, chroma_path: Path | None = None) -> bool:
    """Return True if the vector index is missing, chunker/embedding model changed, or any corpus file drifted."""
    target_dir = corpus_dir if corpus_dir is not None else settings.resolve_path(settings.corpus_dir)
    target_chroma = chroma_path if chroma_path is not None else settings.get_chroma_path()
    manifest_path = target_chroma / _MANIFEST_FILENAME
    if not target_chroma.exists() or not manifest_path.exists():
        return True
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    if manifest.get("chunker_version") != CHUNKER_VERSION:
        return True
    if manifest.get("embedding_model") != settings.embedding_model:
        return True
    current_hashes = _compute_corpus_file_hashes(target_dir)
    return manifest.get("file_hashes") != current_hashes


def delete_document(
    document_id: str,
    *,
    chroma_path: Path | None = None,
    collection_name: str = "banking_knowledge_base",
) -> int:
    """Delete all indexed chunks belonging to `document_id`, update manifest, and return deleted count."""
    target_chroma = chroma_path if chroma_path is not None else settings.get_chroma_path()
    client = chromadb.PersistentClient(path=str(target_chroma))
    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=LocalSentenceTransformerEmbeddingFunction(),
        metadata={"hnsw:space": "cosine"},
    )
    existing = collection.get(where={"document_id": document_id}, include=["metadatas"])
    ids = list(existing.get("ids") or [])
    deleted_exact: set[str] = set()
    legacy_basenames: set[str] = set()
    for m in existing.get("metadatas") or []:
        if not m:
            continue
        source_path = m.get("source_path")
        source_name = m.get("source")
        if source_path:
            deleted_exact.add(str(source_path))
        if source_name:
            src_str = str(source_name)
            deleted_exact.add(src_str)
            if not source_path and "/" not in src_str:
                legacy_basenames.add(src_str)
    if ids:
        collection.delete(ids=ids)
        manifest_path = target_chroma / _MANIFEST_FILENAME
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = {}
        file_hashes = dict(manifest.get("file_hashes") or {})
        for src in deleted_exact:
            file_hashes.pop(src, None)
        for base in legacy_basenames:
            suffix = f"/{base}"
            for k in [key for key in file_hashes if key.endswith(suffix)]:
                file_hashes.pop(k, None)
        manifest.update(
            {
                "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "collection_name": collection_name,
                "chunker_version": CHUNKER_VERSION,
                "embedding_model": settings.embedding_model,
                "file_hashes": file_hashes,
                "total_chunks": int(collection.count()),
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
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
    target_chroma = chroma_path if chroma_path is not None else settings.get_chroma_path()
    target_chroma.mkdir(parents=True, exist_ok=True)

    # Auto-upgrade incremental sync to full reset if chunker version or embedding model changed
    if not reset:
        manifest_path = target_chroma / _MANIFEST_FILENAME
        if manifest_path.exists():
            try:
                existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if (
                    existing_manifest.get("embedding_model") != settings.embedding_model
                    or existing_manifest.get("chunker_version") != CHUNKER_VERSION
                ):
                    logger.info("Chunker/embedding configuration changed; upgrading incremental sync to full reset.")
                    reset = True
            except (OSError, json.JSONDecodeError):
                pass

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

    # Release open Chroma mmap handles so Windows can purge old HNSW directories on both reset and sync
    del collection
    del client
    _release_chroma_system(target_chroma)
    orphans_removed = _cleanup_orphaned_hnsw_dirs(target_chroma)

    manifest = {
        "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "collection_name": collection_name,
        "chunker_version": CHUNKER_VERSION,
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
