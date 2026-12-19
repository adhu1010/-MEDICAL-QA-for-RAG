"""Preprocessing package"""
from .document_processor import MedicalDocumentProcessor, PreparedChunk, chunk_medical_text

__all__ = [
    "QueryPreprocessor",
    "get_query_preprocessor",
    "MedicalDocumentProcessor",
    "PreparedChunk",
    "chunk_medical_text",
]


def __getattr__(name: str):
    if name in {"QueryPreprocessor", "get_query_preprocessor"}:
        from . import query_processor

        return getattr(query_processor, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
