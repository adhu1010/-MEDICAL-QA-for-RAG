"""
Vector-based retrieval using ChromaDB and BioBERT embeddings
"""
from backend.utils import split_into_chunks, deduplicate_results
from backend.models import RetrievedEvidence, ProcessedQuery
from backend.config import settings
from typing import List, Dict, Any, Optional
from loguru import logger
import os
import time

try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    SentenceTransformer = None  # Optional in lightweight serverless deployments

# Fix pydantic compatibility with ChromaDB before importing chromadb
os.environ["CHROMADB_DISABLE_TELEMETRY"] = "true"
os.environ["TOKENIZERS_PARALLELISM"] = "false"


class VectorRetriever:
    """Handles vector-based document retrieval"""

    def __init__(
        self,
        embedding_model: str = None,
        collection_name: Optional[str] = None
    ):
        """
        Initialize vector retriever

        Args:
            embedding_model: HuggingFace model name for embeddings
            collection_name: ChromaDB collection name
        """
        self.embedding_model_name = embedding_model or settings.embedding_model
        self.collection_name = collection_name or getattr(settings, "chroma_collection_name", "medical_documents")
        self.chroma_mode = str(getattr(settings, "chroma_mode", "local")).lower()
        self.normalize_embeddings = getattr(settings, "normalize_embeddings", True)
        self.embedding_backend = str(getattr(settings, "embedding_backend", "auto")).lower()
        self.embedding_model = None
        self._openai_client = None

        self._init_embeddings()

        # Initialize ChromaDB (local persistent, self-hosted HTTP, or Chroma Cloud)
        try:
            import warnings
            warnings.filterwarnings('ignore', category=DeprecationWarning)

            try:
                import chromadb
                chroma_lib = chromadb
            except ImportError as import_err:
                logger.error(f"ChromaDB not installed: {import_err}")
                self.chroma_client = None
                raise

            self.chroma_client = self._create_chroma_client(chroma_lib)
        except Exception as e:
            logger.error(f"Failed to initialize ChromaDB ({self.chroma_mode}): {str(e)}")
            self.chroma_client = None

        self.collection = self._get_or_create_collection()

    def _create_chroma_client(self, chroma_lib):
        """Create ChromaDB client according to CHROMA_MODE ('local', 'http', or 'cloud')."""
        tenant = getattr(settings, "chroma_tenant", "default_tenant")
        database = getattr(settings, "chroma_database", "default_database")
        api_key = getattr(settings, "chroma_api_key", None)
        headers = {"x-chroma-token": api_key, "Authorization": f"Bearer {api_key}"} if api_key else None

        if self.chroma_mode == "cloud":
            if hasattr(chroma_lib, "CloudClient") and api_key:
                client = chroma_lib.CloudClient(
                    tenant=tenant,
                    database=database,
                    api_key=api_key,
                )
                logger.info(f"ChromaDB initialized with CloudClient (tenant={tenant}, db={database})")
                return client

            host = getattr(settings, "chroma_host", None) or "api.trychroma.com"
            port = getattr(settings, "chroma_port", 443)
            ssl = getattr(settings, "chroma_ssl", True)
            client = self._create_http_client(
                chroma_lib, host=host, port=port, ssl=ssl, headers=headers, tenant=tenant, database=database
            )
            logger.info(f"ChromaDB initialized in cloud HTTP mode ({host}:{port}, ssl={ssl})")
            return client

        if self.chroma_mode == "http":
            host = getattr(settings, "chroma_host", None) or "localhost"
            port = getattr(settings, "chroma_port", 8000)
            ssl = getattr(settings, "chroma_ssl", False)
            client = self._create_http_client(
                chroma_lib, host=host, port=port, ssl=ssl, headers=headers, tenant=tenant, database=database
            )
            logger.info(f"ChromaDB initialized with HttpClient ({host}:{port}, ssl={ssl})")
            return client

        # Default: local PersistentClient
        os.makedirs(str(settings.vector_store_path), exist_ok=True)
        try:
            client = chroma_lib.PersistentClient(
                path=str(settings.vector_store_path)
            )
            logger.info(
                f"ChromaDB initialized with PersistentClient at {settings.vector_store_path}")
            return client
        except TypeError:
            client = chroma_lib.Client(
                chroma_lib.Settings(
                    chroma_db_impl="duckdb+parquet",
                    persist_directory=str(settings.vector_store_path),
                    anonymized_telemetry=False
                )
            )
            logger.info(
                f"ChromaDB initialized with legacy Client at {settings.vector_store_path}")
            return client

    @staticmethod
    def _create_http_client(
        chroma_lib,
        host: str,
        port: int,
        ssl: bool,
        headers: Optional[Dict[str, str]],
        tenant: str,
        database: str,
    ):
        """Instantiate chromadb.HttpClient across 0.4.x and 0.5+ signatures."""
        kwargs: Dict[str, Any] = {"host": host, "port": port, "ssl": ssl}
        if headers:
            kwargs["headers"] = headers
        try:
            return chroma_lib.HttpClient(
                **kwargs,
                tenant=tenant,
                database=database,
            )
        except TypeError:
            return chroma_lib.HttpClient(**kwargs)

    def _collection_metadata(self) -> Dict[str, Any]:
        return {
            "hnsw:space": "cosine",
            "hnsw:M": getattr(settings, "chroma_hnsw_m", 32),
            "hnsw:construction_ef": getattr(settings, "chroma_hnsw_construction_ef", 200),
            "hnsw:search_ef": getattr(settings, "chroma_hnsw_search_ef", 100),
        }

    def _get_or_create_collection(self):
        if not self.chroma_client:
            return None
        try:
            collection = self.chroma_client.get_or_create_collection(
                name=self.collection_name,
                metadata=self._collection_metadata(),
            )
            logger.info(f"Loaded ChromaDB collection: {self.collection_name}")
            return collection
        except Exception as exc:
            try:
                collection = self.chroma_client.get_or_create_collection(
                    name=self.collection_name,
                    metadata={"hnsw:space": "cosine"},
                )
                logger.info(f"Loaded ChromaDB collection with cosine metadata: {self.collection_name}")
                return collection
            except Exception as e:
                logger.error(f"Error initializing ChromaDB collection ({exc}): {e}")
                return None

    def reset_collection(self) -> bool:
        """Delete and recreate the ChromaDB collection for a clean rebuild."""
        if not self.chroma_client:
            logger.error("ChromaDB client not initialized")
            return False
        try:
            try:
                self.chroma_client.delete_collection(name=self.collection_name)
            except Exception:
                pass
            self.collection = self._get_or_create_collection()
            logger.info(f"Reset ChromaDB collection: {self.collection_name}")
            return self.collection is not None
        except Exception as e:
            logger.error(f"Error resetting ChromaDB collection: {e}")
            return False

    def _init_embeddings(self):
        """Initialize local SentenceTransformer or lightweight API embedding backend."""
        openai_key = getattr(settings, "openai_api_key", None) or getattr(settings, "ai_gateway_api_key", None)
        hf_key = getattr(settings, "huggingface_api_key", None)
        if openai_key == "your_openai_api_key_here":
            openai_key = None
        if hf_key == "your_huggingface_key_here":
            hf_key = None

        if self.embedding_backend == "openai" or (
            self.embedding_backend == "auto" and SentenceTransformer is None and openai_key
        ):
            try:
                import openai
                base_url = getattr(settings, "openai_base_url", None)
                if not base_url and getattr(settings, "ai_gateway_api_key", None):
                    base_url = "https://ai-gateway.vercel.sh/v1"
                self._openai_client = openai.OpenAI(api_key=openai_key, base_url=base_url)
                self.embedding_backend = "openai"
                logger.info("Initialized OpenAI/AI Gateway embedding backend")
                return
            except Exception as e:
                logger.warning(f"Failed to initialize OpenAI embedding client: {e}")

        if self.embedding_backend == "huggingface_api" or (
            self.embedding_backend == "auto" and SentenceTransformer is None and hf_key
        ):
            self.embedding_backend = "huggingface_api"
            logger.info("Initialized HuggingFace Inference API embedding backend")
            return

        if SentenceTransformer is not None and self.embedding_backend in {"auto", "local"}:
            logger.info(f"Loading embedding model: {self.embedding_model_name}")
            device = getattr(settings, "embedding_device", None)
            st_kwargs = {"device": device} if device else {}
            try:
                self.embedding_model = SentenceTransformer(self.embedding_model_name, **st_kwargs)
                self.embedding_backend = "local"
                logger.info("Embedding model loaded successfully")
                return
            except Exception as e:
                logger.warning(f"Failed to load {self.embedding_model_name} ({e}), trying MiniLM fallback")
                try:
                    self.embedding_model = SentenceTransformer("all-MiniLM-L6-v2", **st_kwargs)
                    self.embedding_backend = "local"
                    return
                except Exception as inner_err:
                    logger.warning(f"Local embedding fallback failed: {inner_err}")

        self.embedding_backend = "none"
        logger.warning(
            "No embedding backend available (sentence-transformers not installed and no API key set); "
            "vector retrieval will return empty results while BM25 and KG remain active."
        )

    def embed_text(self, text: str) -> List[float]:
        """Generate normalized embedding for text using local model or configured API."""
        if not text:
            return []
        results = self.embed_batch([text])
        return results[0] if results else []

    def embed_batch(self, texts: List[str], batch_size: int = 64) -> List[List[float]]:
        """Generate normalized embeddings for a batch of texts efficiently."""
        if not texts:
            return []

        if self.embedding_backend == "openai" and self._openai_client is not None:
            try:
                model = self.embedding_model_name
                if "/" in model or model.startswith("."):
                    model = "text-embedding-3-small"
                resp = self._openai_client.embeddings.create(model=model, input=texts)
                return [item.embedding for item in resp.data]
            except Exception as e:
                logger.error(f"OpenAI embedding error: {e}")
                return []

        if self.embedding_backend == "huggingface_api":
            try:
                import requests
                hf_key = getattr(settings, "huggingface_api_key", None)
                model_id = self.embedding_model_name
                if model_id.startswith("."):
                    model_id = "sentence-transformers/all-MiniLM-L6-v2"
                url = f"https://router.huggingface.co/hf-inference/models/{model_id}/pipeline/feature-extraction"
                resp = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {hf_key}"},
                    json={"inputs": texts, "options": {"wait_for_model": True}},
                    timeout=30,
                )
                resp.raise_for_status()
                data = resp.json()
                if data and isinstance(data[0], list) and data[0] and isinstance(data[0][0], list):
                    # Mean-pool token embeddings if model returns per-token vectors
                    return [
                        [sum(tok[d] for tok in vec) / len(vec) for d in range(len(vec[0]))]
                        for vec in data
                    ]
                return data
            except Exception as e:
                logger.error(f"HuggingFace API embedding error: {e}")
                return []

        if self.embedding_model is None:
            return []

        try:
            try:
                embeddings = self.embedding_model.encode(
                    texts,
                    batch_size=batch_size,
                    convert_to_tensor=False,
                    show_progress_bar=False,
                    normalize_embeddings=self.normalize_embeddings,
                )
            except TypeError:
                embeddings = self.embedding_model.encode(
                    texts,
                    batch_size=batch_size,
                    convert_to_tensor=False,
                    show_progress_bar=False,
                )
            return embeddings.tolist()
        except Exception as e:
            logger.error(f"Error generating batch embeddings: {e}")
            return []

    def _upsert_batch_with_retry(
        self,
        embeddings: List[List[float]],
        documents: List[str],
        metadatas: List[Dict[str, Any]],
        ids: List[str],
        max_attempts: int = 3,
    ) -> None:
        """Upsert a batch into ChromaDB with exponential backoff for cloud HTTP stability."""
        last_err: Optional[Exception] = None
        for attempt in range(1, max_attempts + 1):
            try:
                if hasattr(self.collection, "upsert"):
                    self.collection.upsert(
                        embeddings=embeddings,
                        documents=documents,
                        metadatas=metadatas,
                        ids=ids,
                    )
                else:
                    self.collection.add(
                        embeddings=embeddings,
                        documents=documents,
                        metadatas=metadatas,
                        ids=ids,
                    )
                return
            except Exception as exc:
                last_err = exc
                if attempt < max_attempts:
                    delay = float(2 ** (attempt - 1))
                    logger.warning(
                        f"ChromaDB batch upsert attempt {attempt} failed ({exc}); retrying in {delay}s"
                    )
                    time.sleep(delay)
        if last_err is not None:
            raise last_err

    def add_documents(
        self,
        documents: List[str],
        metadatas: Optional[List[Dict[str, Any]]] = None,
        ids: Optional[List[str]] = None
    ) -> bool:
        """
        Upsert documents into vector store with automatic batching and retry.
        """
        if not self.collection:
            logger.error("ChromaDB collection not initialized")
            return False

        try:
            if ids is None:
                ids = [f"doc_{i}" for i in range(len(documents))]

            if metadatas is None:
                metadatas = [{} for _ in documents]

            # Cloud/HTTP payloads perform reliably at ~500 chunks/request
            BATCH_SIZE = max(1, min(5000, getattr(settings, "chroma_batch_size", 500)))
            total_docs = len(documents)

            logger.info(
                f"Upserting {total_docs} document chunks in batches of {BATCH_SIZE} (mode={self.chroma_mode})")

            for start_idx in range(0, total_docs, BATCH_SIZE):
                end_idx = min(start_idx + BATCH_SIZE, total_docs)
                batch_docs = documents[start_idx:end_idx]
                batch_ids = ids[start_idx:end_idx]
                batch_metadata = metadatas[start_idx:end_idx]

                logger.info(
                    f"  Processing batch {start_idx//BATCH_SIZE + 1}: chunks {start_idx+1} to {end_idx}")
                batch_embeddings = self.embed_batch(batch_docs)

                self._upsert_batch_with_retry(
                    embeddings=batch_embeddings,
                    documents=batch_docs,
                    metadatas=batch_metadata,
                    ids=batch_ids,
                )

                logger.info(
                    f"  ✓ Batch {start_idx//BATCH_SIZE + 1} complete: {len(batch_docs)} chunks stored")

            logger.info(
                f"✓ Successfully stored all {total_docs} chunks in vector store")
            return True

        except Exception as e:
            logger.error(f"Error adding documents: {e}")
            return False

    def retrieve(
        self,
        query: ProcessedQuery,
        top_k: int = None,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[RetrievedEvidence]:
        """
        Retrieve relevant documents for query with optional ChromaDB metadata filter.
        """
        if not self.collection:
            logger.warning("ChromaDB collection not available")
            return []

        top_k = top_k or settings.top_k_vector

        try:
            query_embedding = self.embed_text(query.normalized_question)
            if not query_embedding:
                return []

            query_kwargs: Dict[str, Any] = {
                "query_embeddings": [query_embedding],
                "n_results": top_k,
                "include": ["documents", "metadatas", "distances"],
            }
            if where:
                query_kwargs["where"] = where

            results = self.collection.query(**query_kwargs)

            evidences = []
            if results and results['documents']:
                logger.info(
                    f"Raw retrieval found {len(results['documents'][0])} documents")
                for i, doc in enumerate(results['documents'][0]):
                    distance = results['distances'][0][i]
                    confidence = max(0.0, 1.0 - distance)

                    logger.info(
                        f"  Doc {i}: distance={distance:.4f}, confidence={confidence:.4f}, threshold={settings.similarity_threshold}")

                    if confidence >= settings.similarity_threshold:
                        metadata = results['metadatas'][0][i] if results['metadatas'] else {}
                        evidences.append(
                            RetrievedEvidence(
                                source_type="vector",
                                content=doc,
                                confidence=confidence,
                                metadata=metadata,
                            )
                        )

            logger.info(
                f"Retrieved {len(evidences)} documents from vector store")
            return evidences

        except Exception as e:
            logger.error(f"Error during retrieval: {e}")
            return []

    def get_collection_stats(self) -> Dict[str, Any]:
        """Get statistics about the vector store"""
        if not self.collection:
            return {"error": "Collection not initialized", "mode": self.chroma_mode}

        try:
            count = self.collection.count()
            stats: Dict[str, Any] = {
                "mode": self.chroma_mode,
                "collection_name": self.collection.name,
                "document_count": count,
                "embedding_model": self.embedding_model_name,
            }
            if self.chroma_mode in {"http", "cloud"}:
                stats["host"] = getattr(settings, "chroma_host", None) or "api.trychroma.com"
                stats["tenant"] = getattr(settings, "chroma_tenant", "default_tenant")
                stats["database"] = getattr(settings, "chroma_database", "default_database")
            return stats
        except Exception as e:
            logger.error(f"Error getting stats: {e}")
            return {"error": str(e), "mode": self.chroma_mode}


# Singleton instance
_retriever_instance = None


def get_vector_retriever() -> VectorRetriever:
    """Get or create VectorRetriever singleton"""
    global _retriever_instance
    if _retriever_instance is None:
        _retriever_instance = VectorRetriever()
    return _retriever_instance
