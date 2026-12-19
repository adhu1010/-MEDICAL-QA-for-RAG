"""
Build ChromaDB vector store (and optionally synchronized BM25 index) from
chunked medical documents with full provenance citations.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import List

try:
    from loguru import logger
except ImportError:
    class SimpleLogger:
        def info(self, msg): print(msg)
        def warning(self, msg): print(f"WARNING: {msg}")
        def error(self, msg): print(f"ERROR: {msg}")
    logger = SimpleLogger()

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import settings
from backend.preprocessing.document_processor import MedicalDocumentProcessor, PreparedChunk
from backend.retrievers import get_sparse_retriever, get_vector_retriever


def _resolve_path(path: Path) -> Path:
    """Resolve relative config paths against PROJECT_ROOT."""
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def load_medquad_chunks(processor: MedicalDocumentProcessor) -> List[PreparedChunk]:
    """Load MedQuAD QA pairs, chunk answers, and attach source/URL citations."""
    data_dir = _resolve_path(settings.data_dir)
    medquad_dir = _resolve_path(settings.medquad_path)

    processed_file = data_dir / "medquad_processed.json"
    sample_file = medquad_dir / "sample_qa_pairs.json"

    target_file = processed_file if processed_file.exists() else sample_file
    if not target_file.exists():
        logger.warning(f"No MedQuAD file found at {processed_file} or {sample_file}")
        return []

    logger.info(f"Loading MedQuAD dataset from {target_file}")
    data = json.loads(target_file.read_text(encoding="utf-8"))
    chunks = processor.prepare_medquad_records(data)
    logger.info(f"Prepared {len(chunks)} MedQuAD chunks from {len(data)} QA pairs")
    return chunks


def load_pubmed_chunks(processor: MedicalDocumentProcessor) -> List[PreparedChunk]:
    """Load all PubMed JSON files, chunk abstracts, and attach PMID/DOI/URL citations."""
    data_dir = _resolve_path(settings.data_dir)
    pubmed_dir = _resolve_path(settings.pubmed_path)
    enterprise_pubmed_dir = data_dir / "enterprise" / "pubmed"

    json_files: List[Path] = []
    for folder in (pubmed_dir, enterprise_pubmed_dir):
        if folder.exists():
            json_files.extend(sorted(folder.glob("*.json")))

    if not json_files:
        logger.warning(f"No PubMed JSON files found in {pubmed_dir}")
        return []

    all_records = []
    seen_pmids = set()
    for file_path in json_files:
        try:
            items = json.loads(file_path.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = [items]
            for item in items:
                pmid = str(item.get("pmid") or "").strip()
                if pmid and pmid in seen_pmids:
                    continue
                if pmid:
                    seen_pmids.add(pmid)
                all_records.append(item)
            logger.info(f"Loaded PubMed file: {file_path.name} ({len(items)} records)")
        except Exception as exc:
            logger.warning(f"Failed reading {file_path}: {exc}")

    chunks = processor.prepare_pubmed_records(all_records)
    logger.info(f"Prepared {len(chunks)} PubMed chunks from {len(all_records)} articles")
    return chunks


def load_custom_chunks(processor: MedicalDocumentProcessor) -> List[PreparedChunk]:
    """Load custom medical documents (.json, .jsonl, .txt, .md, .pdf) from data/custom/."""
    custom_dir = _resolve_path(settings.custom_docs_path)
    if not custom_dir.exists():
        return []

    chunks, warnings = processor.load_custom_directory(custom_dir)
    for warn in warnings:
        logger.warning(warn)
    if chunks:
        logger.info(f"Prepared {len(chunks)} custom document chunks from {custom_dir}")
    return chunks


def load_all_prepared_chunks(
    chunk_size: int = None,
    chunk_overlap: int = None,
) -> List[PreparedChunk]:
    """Load, chunk, and deduplicate all medical corpora with consistent citations."""
    processor = MedicalDocumentProcessor(
        chunk_size=chunk_size or settings.chunk_size,
        chunk_overlap=chunk_overlap or settings.chunk_overlap,
    )

    all_chunks: List[PreparedChunk] = []
    all_chunks.extend(load_medquad_chunks(processor))
    all_chunks.extend(load_pubmed_chunks(processor))
    all_chunks.extend(load_custom_chunks(processor))

    # Deduplicate by deterministic chunk_id across sources
    unique_chunks: List[PreparedChunk] = []
    seen_ids = set()
    for chunk in all_chunks:
        if chunk.chunk_id not in seen_ids:
            seen_ids.add(chunk.chunk_id)
            unique_chunks.append(chunk)

    logger.info(f"Total unique prepared chunks: {len(unique_chunks)}")
    return unique_chunks


def build_vector_store(
    reset: bool = False,
    with_sparse: bool = True,
    chunk_size: int = None,
    chunk_overlap: int = None,
) -> bool:
    """Build ChromaDB (and synchronized BM25 index) from chunked medical documents."""
    logger.info("Building vector store with chunking and citations")
    chunks = load_all_prepared_chunks(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    if not chunks:
        logger.error("No documents to add to vector store!")
        return False

    documents = [c.content for c in chunks]
    metadatas = [c.metadata for c in chunks]
    ids = [c.chunk_id for c in chunks]

    retriever = get_vector_retriever()
    if reset:
        retriever.reset_collection()

    success = retriever.add_documents(
        documents=documents,
        metadatas=metadatas,
        ids=ids,
    )

    if not success:
        logger.error("✗ Failed to build vector store")
        return False

    stats = retriever.get_collection_stats()
    logger.info(f"✓ ChromaDB stats: {stats}")

    if with_sparse:
        logger.info("Synchronizing BM25 sparse index with the exact same chunks...")
        sparse_retriever = get_sparse_retriever()
        sparse_ok = sparse_retriever.build_index(
            documents=documents,
            metadatas=metadatas,
            ids=ids,
        )
        if sparse_ok:
            logger.info(f"✓ BM25 stats: {sparse_retriever.get_stats()}")
        else:
            logger.warning("BM25 sparse index synchronization failed")

    return True


def main():
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Chunk medical documents with citations and build ChromaDB (+ BM25)."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete and recreate the ChromaDB collection before ingesting",
    )
    parser.add_argument(
        "--no-sparse",
        action="store_true",
        help="Skip rebuilding the synchronized BM25 sparse index",
    )
    parser.add_argument("--chunk-size", type=int, default=settings.chunk_size, help="Chunk size in words")
    parser.add_argument("--chunk-overlap", type=int, default=settings.chunk_overlap, help="Overlap in words")
    args = parser.parse_args()

    _resolve_path(settings.data_dir).mkdir(parents=True, exist_ok=True)
    _resolve_path(settings.vector_store_path).mkdir(parents=True, exist_ok=True)

    success = build_vector_store(
        reset=args.reset,
        with_sparse=not args.no_sparse,
        chunk_size=args.chunk_size,
        chunk_overlap=args.chunk_overlap,
    )

    if success:
        logger.info("\n✓ Vector store build complete!")
        logger.info(f"Location: {_resolve_path(settings.vector_store_path)}")
    else:
        logger.error("\n✗ Vector store build failed")
        logger.info("Make sure data files exist in data/ (e.g. run scripts/download_data.py)")


if __name__ == "__main__":
    main()
