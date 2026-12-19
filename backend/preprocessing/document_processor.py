"""
Medical document preparation, sentence-aware chunking, and citation formatting.

Produces unified document chunks with flat, ChromaDB-compatible citation metadata
for MedQuAD QA pairs, PubMed abstracts, and custom medical documents (JSON, JSONL,
TXT, Markdown, and PDF).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


@dataclass
class PreparedChunk:
    """A single chunked medical document ready for vector and sparse indexing."""

    chunk_id: str
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)


def _clean_whitespace(text: str) -> str:
    """Collapse excessive whitespace while preserving paragraph structure."""
    if not text:
        return ""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    # Keep single blank lines between paragraphs
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _split_sentences(text: str) -> List[str]:
    """Split medical text into sentences without breaking common decimals/abbreviations."""
    text = _clean_whitespace(text)
    if not text:
        return []
    # Split on sentence-ending punctuation followed by whitespace and uppercase/digit
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])", text)
    return [p.strip() for p in parts if p.strip()]


def chunk_medical_text(
    text: str,
    chunk_size: int = 300,
    chunk_overlap: int = 50,
    prefix: str = "",
) -> List[str]:
    """
    Split medical text into sentence-aware overlapping chunks measured in words.

    Defaults (300 words, 50-word overlap) keep chunks safely under BioBERT's
    512-WordPiece token limit even with dense medical terminology.
    """
    cleaned = _clean_whitespace(text)
    if not cleaned:
        return []

    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and < chunk_size")

    prefix_words = len(prefix.split()) if prefix else 0
    effective_budget = max(50, chunk_size - prefix_words)

    sentences = _split_sentences(cleaned)
    if not sentences:
        return []

    chunks: List[str] = []
    current_sentences: List[str] = []
    current_words = 0

    for sentence in sentences:
        s_words = sentence.split()
        # Handle a single unusually long sentence by hard-slicing words
        if len(s_words) > effective_budget:
            if current_sentences:
                chunks.append(" ".join(current_sentences))
                current_sentences = []
                current_words = 0

            step = max(1, effective_budget - chunk_overlap)
            for start in range(0, len(s_words), step):
                part = " ".join(s_words[start : start + effective_budget])
                chunks.append(part)
                if start + effective_budget >= len(s_words):
                    break
            continue

        if current_words + len(s_words) > effective_budget and current_sentences:
            chunks.append(" ".join(current_sentences))
            # Retain trailing sentences up to chunk_overlap words
            overlap_sentences: List[str] = []
            overlap_words = 0
            for prev in reversed(current_sentences):
                prev_len = len(prev.split())
                if overlap_words + prev_len <= chunk_overlap:
                    overlap_sentences.insert(0, prev)
                    overlap_words += prev_len
                else:
                    break
            current_sentences = overlap_sentences
            current_words = overlap_words

        current_sentences.append(sentence)
        current_words += len(s_words)

    if current_sentences:
        chunks.append(" ".join(current_sentences))

    if prefix:
        prefix_clean = prefix.strip()
        return [f"{prefix_clean}\n{c}" for c in chunks]
    return chunks


def make_doc_id(source: str, unique_key: str) -> str:
    """Create a short, deterministic document ID."""
    digest = hashlib.sha256(f"{source}:{unique_key}".encode("utf-8")).hexdigest()[:16]
    return f"{source}_{digest}"


def sanitize_metadata(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure every metadata value is a ChromaDB-compatible scalar (str, int, float, bool)."""
    clean: Dict[str, Any] = {}
    for key, val in meta.items():
        if val is None:
            continue
        if isinstance(val, (str, int, float, bool)):
            clean[key] = val
        elif isinstance(val, (list, tuple, set)):
            clean[key] = ", ".join(str(v) for v in val if v is not None)
        else:
            clean[key] = str(val)
    return clean


def format_pubmed_citation(
    pmid: str = "",
    title: str = "",
    authors: str = "",
    journal: str = "",
    year: Any = "",
    doi: str = "",
    url: str = "",
) -> str:
    """Format a standard biomedical citation for a PubMed record."""
    parts: List[str] = []
    if authors:
        parts.append(authors.strip().rstrip("."))
    if year:
        parts.append(f"({year})")
    if title:
        parts.append(f'"{title.strip().rstrip(".")}."')
    if journal:
        parts.append(f"{journal.strip().rstrip('.')}.")
    if pmid:
        parts.append(f"PMID: {pmid}")
    if doi:
        parts.append(f"DOI: {doi}")
    canonical_url = url or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
    if canonical_url:
        parts.append(canonical_url)
    return " ".join(parts).strip()


def format_medquad_citation(
    source_org: str = "",
    category: str = "",
    question: str = "",
    url: str = "",
    source_file: str = "",
) -> str:
    """Format a citation string for a MedQuAD QA pair."""
    org = source_org or "MedQuAD"
    header = f"{org} (MedQuAD)"
    if category:
        header += f" - {category}"
    details: List[str] = [header]
    if question:
        details.append(f'"{question.strip()}"')
    if url:
        details.append(url.strip())
    elif source_file:
        details.append(f"[{source_file}]")
    return " | ".join(details)


def format_custom_citation(
    title: str,
    source_org: str = "",
    authors: str = "",
    year: Any = "",
    url: str = "",
    page: Optional[int] = None,
    filename: str = "",
) -> str:
    """Format a citation string for a custom medical document (guideline, textbook, PDF)."""
    parts: List[str] = []
    if authors:
        parts.append(authors.strip().rstrip("."))
    elif source_org:
        parts.append(source_org.strip())
    if year:
        parts.append(f"({year})")
    if title:
        parts.append(f'"{title.strip()}"')
    if page is not None:
        parts.append(f"p. {page}")
    if url:
        parts.append(url.strip())
    elif filename:
        parts.append(f"[{filename}]")
    return " ".join(parts).strip()


class MedicalDocumentProcessor:
    """Loads, chunks, deduplicates, and attaches citations to medical corpora."""

    def __init__(self, chunk_size: int = 300, chunk_overlap: int = 50):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def prepare_medquad_records(self, records: Iterable[Dict[str, Any]]) -> List[PreparedChunk]:
        """Convert MedQuAD JSON items into chunked documents with full citations."""
        prepared: List[PreparedChunk] = []
        seen_ids = set()

        for item in records:
            question = _clean_whitespace(str(item.get("question", "")))
            answer = _clean_whitespace(str(item.get("answer", "")))
            if not question or not answer:
                continue

            source_org = str(item.get("source") or item.get("source_org") or "").strip()
            category = str(item.get("category") or "General").strip()
            focus = str(item.get("focus") or "").strip()
            qa_type = str(item.get("type") or "general").strip()
            url = str(item.get("url") or "").strip()
            source_file = str(item.get("source_file") or "").strip()
            doc_id = make_doc_id("medquad", f"{question}|{answer[:200]}")

            citation = str(item.get("citation") or "").strip() or format_medquad_citation(
                source_org=source_org,
                category=category,
                question=question,
                url=url,
                source_file=source_file,
            )

            prefix = f"Q: {question}"
            text_chunks = chunk_medical_text(
                answer,
                chunk_size=self.chunk_size,
                chunk_overlap=self.chunk_overlap,
                prefix="",
            )
            total_chunks = len(text_chunks)

            for idx, body in enumerate(text_chunks):
                content = f"{prefix}\nA: {body}"
                chunk_id = f"{doc_id}_c{idx}"
                if chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk_id)

                metadata = sanitize_metadata(
                    {
                        "source": "medquad",
                        "source_org": source_org or "MedQuAD",
                        "category": category,
                        "focus": focus,
                        "qa_type": qa_type,
                        "title": question,
                        "url": url,
                        "source_file": source_file,
                        "citation": citation,
                        "doc_id": doc_id,
                        "chunk_index": idx,
                        "total_chunks": total_chunks,
                    }
                )
                prepared.append(PreparedChunk(chunk_id=chunk_id, content=content, metadata=metadata))

        return prepared

    def prepare_pubmed_records(self, records: Iterable[Dict[str, Any]]) -> List[PreparedChunk]:
        """Convert PubMed JSON items into chunked documents with full citations."""
        prepared: List[PreparedChunk] = []
        seen_ids = set()

        for item in records:
            pmid = str(item.get("pmid") or "").strip()
            title = _clean_whitespace(str(item.get("title", "")))
            abstract = _clean_whitespace(str(item.get("abstract", "")))
            if not title and not abstract:
                continue

            authors_raw = item.get("authors", "")
            if isinstance(authors_raw, list):
                authors = ", ".join(str(a) for a in authors_raw)
            else:
                authors = str(authors_raw or "").strip()

            journal = str(item.get("journal") or "").strip()
            year = item.get("year", "")
            doi = str(item.get("doi") or "").strip()
            url = str(item.get("url") or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")).strip()
            keywords = item.get("keywords", [])
            topic = str(item.get("topic") or "").strip()

            doc_id = make_doc_id("pubmed", pmid or f"{title}|{abstract[:200]}")
            citation = str(item.get("citation") or "").strip() or format_pubmed_citation(
                pmid=pmid,
                title=title,
                authors=authors,
                journal=journal,
                year=year,
                doi=doi,
                url=url,
            )

            prefix = f"Title: {title}" if title else ""
            body_text = abstract or title
            chunks = chunk_medical_text(
                body_text,
                chunk_size=self.chunk_size,
                chunk_overlap=self.chunk_overlap,
                prefix=prefix,
            )
            total_chunks = len(chunks)

            for idx, content in enumerate(chunks):
                chunk_id = f"{doc_id}_c{idx}"
                if chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk_id)

                metadata = sanitize_metadata(
                    {
                        "source": "pubmed",
                        "source_org": journal or "PubMed",
                        "pmid": pmid,
                        "doi": doi,
                        "title": title,
                        "authors": authors,
                        "journal": journal,
                        "year": year,
                        "keywords": keywords,
                        "topic": topic,
                        "url": url,
                        "citation": citation,
                        "doc_id": doc_id,
                        "chunk_index": idx,
                        "total_chunks": total_chunks,
                    }
                )
                prepared.append(PreparedChunk(chunk_id=chunk_id, content=content, metadata=metadata))

        return prepared

    def prepare_custom_records(self, records: Iterable[Dict[str, Any]]) -> List[PreparedChunk]:
        """
        Convert arbitrary custom medical documents into chunked documents with citations.

        Expected record keys:
          - text / content (required)
          - title (optional, defaults to filename or first line)
          - source / source_org, authors, year, url, doi, category, page, filename
        """
        prepared: List[PreparedChunk] = []
        seen_ids = set()

        for item in records:
            text = _clean_whitespace(str(item.get("text") or item.get("content") or ""))
            if not text:
                continue

            filename = str(item.get("filename") or "").strip()
            title = _clean_whitespace(str(item.get("title") or filename or "Medical Document"))
            source_type = str(item.get("source") or "custom").strip().lower()
            source_org = str(item.get("source_org") or item.get("publisher") or "").strip()
            authors = str(item.get("authors") or "").strip()
            year = item.get("year", "")
            url = str(item.get("url") or "").strip()
            doi = str(item.get("doi") or "").strip()
            category = str(item.get("category") or "").strip()
            page = item.get("page")

            unique_key = f"{title}|{filename}|{page}|{text[:200]}"
            doc_id = make_doc_id(source_type, unique_key)
            citation = str(item.get("citation") or "").strip() or format_custom_citation(
                title=title,
                source_org=source_org,
                authors=authors,
                year=year,
                url=url,
                page=int(page) if isinstance(page, int) else None,
                filename=filename,
            )

            prefix = f"Title: {title}"
            if page is not None:
                prefix += f" (Page {page})"

            chunks = chunk_medical_text(
                text,
                chunk_size=self.chunk_size,
                chunk_overlap=self.chunk_overlap,
                prefix=prefix,
            )
            total_chunks = len(chunks)

            for idx, content in enumerate(chunks):
                chunk_id = f"{doc_id}_c{idx}"
                if chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk_id)

                metadata = sanitize_metadata(
                    {
                        "source": source_type,
                        "source_org": source_org or source_type,
                        "title": title,
                        "authors": authors,
                        "year": year,
                        "doi": doi,
                        "url": url,
                        "category": category,
                        "filename": filename,
                        "page": page,
                        "citation": citation,
                        "doc_id": doc_id,
                        "chunk_index": idx,
                        "total_chunks": total_chunks,
                    }
                )
                prepared.append(PreparedChunk(chunk_id=chunk_id, content=content, metadata=metadata))

        return prepared

    def load_custom_directory(self, directory: Path) -> Tuple[List[PreparedChunk], List[str]]:
        """
        Load and chunk all custom documents (.json, .jsonl, .txt, .md, .pdf) from a directory.

        Sidecar `.meta.json` files (e.g. `guideline.pdf.meta.json`) are automatically
        merged into document metadata for rich citations.
        """
        if not directory.exists():
            return [], []

        raw_records: List[Dict[str, Any]] = []
        warnings: List[str] = []

        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            if path.name.endswith(".meta.json") or path.name.lower() == "readme.md":
                continue

            sidecar = self._load_sidecar_metadata(path)
            suffix = path.suffix.lower()

            if suffix == ".json":
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    items = data if isinstance(data, list) else [data]
                    for item in items:
                        if isinstance(item, dict):
                            merged = {**sidecar, **item, "filename": item.get("filename", path.name)}
                            raw_records.append(merged)
                except Exception as exc:
                    warnings.append(f"Failed to read JSON {path}: {exc}")

            elif suffix == ".jsonl":
                try:
                    for line in path.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        item = json.loads(line)
                        if isinstance(item, dict):
                            merged = {**sidecar, **item, "filename": item.get("filename", path.name)}
                            raw_records.append(merged)
                except Exception as exc:
                    warnings.append(f"Failed to read JSONL {path}: {exc}")

            elif suffix in {".txt", ".md"}:
                try:
                    text = path.read_text(encoding="utf-8")
                    raw_records.append(
                        {
                            "title": sidecar.get("title") or path.stem.replace("_", " ").replace("-", " "),
                            "text": text,
                            "filename": path.name,
                            **sidecar,
                        }
                    )
                except Exception as exc:
                    warnings.append(f"Failed to read text file {path}: {exc}")

            elif suffix == ".pdf":
                pdf_records, pdf_warn = self._extract_pdf_records(path, sidecar)
                raw_records.extend(pdf_records)
                if pdf_warn:
                    warnings.append(pdf_warn)

        return self.prepare_custom_records(raw_records), warnings

    @staticmethod
    def _load_sidecar_metadata(path: Path) -> Dict[str, Any]:
        sidecar_path = Path(f"{path}.meta.json")
        if sidecar_path.exists():
            try:
                data = json.loads(sidecar_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    @staticmethod
    def _extract_pdf_records(
        path: Path, sidecar: Dict[str, Any]
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError:
            return [], f"Skipped PDF {path.name}: install 'pypdf' to ingest PDF files"

        try:
            reader = PdfReader(str(path))
            records: List[Dict[str, Any]] = []
            title = sidecar.get("title") or path.stem.replace("_", " ").replace("-", " ")
            for page_idx, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                if not page_text:
                    continue
                records.append(
                    {
                        **sidecar,
                        "title": title,
                        "text": page_text,
                        "page": page_idx,
                        "filename": path.name,
                        "source": sidecar.get("source", "pdf"),
                    }
                )
            return records, None
        except Exception as exc:
            return [], f"Failed to parse PDF {path.name}: {exc}"
