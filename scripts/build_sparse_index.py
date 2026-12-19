"""
Build BM25 sparse retrieval index using the exact same chunked corpus and
citation metadata as ChromaDB so RRF fusion merges identical documents cleanly.
"""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from loguru import logger
from backend.config import settings
from backend.retrievers.sparse_retriever import get_sparse_retriever
from scripts.build_vector_store import load_all_prepared_chunks


def build_sparse_index(chunk_size: int = None, chunk_overlap: int = None) -> bool:
    """Build the BM25 sparse index from all chunked and cited documents."""
    logger.info("Building BM25 sparse index")
    chunks = load_all_prepared_chunks(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    if not chunks:
        logger.error("No documents to add to BM25 index!")
        return False

    documents = [c.content for c in chunks]
    metadatas = [c.metadata for c in chunks]
    ids = [c.chunk_id for c in chunks]

    retriever = get_sparse_retriever()
    success = retriever.build_index(
        documents=documents,
        metadatas=metadatas,
        ids=ids,
    )

    if success:
        logger.info("✓ BM25 sparse index built successfully")
        logger.info(f"Stats: {retriever.get_stats()}")
    else:
        logger.error("✗ Failed to build BM25 index")

    return success


def main():
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Build BM25 sparse index from chunked medical documents")
    parser.add_argument("--chunk-size", type=int, default=settings.chunk_size, help="Chunk size in words")
    parser.add_argument("--chunk-overlap", type=int, default=settings.chunk_overlap, help="Overlap in words")
    args = parser.parse_args()

    settings.data_dir.mkdir(parents=True, exist_ok=True)

    success = build_sparse_index(chunk_size=args.chunk_size, chunk_overlap=args.chunk_overlap)
    if success:
        logger.info("\n✓ BM25 sparse index build complete!")
        logger.info(f"Location: {settings.data_dir / 'bm25_index.pkl'}")
    else:
        logger.error("\n✗ BM25 index build failed")


if __name__ == "__main__":
    main()
