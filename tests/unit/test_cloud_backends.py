"""
Unit tests for cloud-managed Neo4j (AuraDB) and cloud/HTTP ChromaDB retriever logic.
"""
import importlib
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def _install_missing_stubs():
    """Install lightweight stubs only for optional packages absent in bare Python."""
    if "loguru" not in sys.modules:
        try:
            import loguru  # noqa: F401
        except ImportError:
            loguru_mod = types.ModuleType("loguru")
            loguru_mod.logger = MagicMock()
            sys.modules["loguru"] = loguru_mod

    if "pydantic_settings" not in sys.modules:
        try:
            import pydantic_settings  # noqa: F401
        except ImportError:
            from pydantic import BaseModel

            ps_mod = types.ModuleType("pydantic_settings")

            class _FakeBaseSettings(BaseModel):
                model_config = {"extra": "ignore"}

            ps_mod.BaseSettings = _FakeBaseSettings
            sys.modules["pydantic_settings"] = ps_mod

    if "networkx" not in sys.modules:
        try:
            import networkx  # noqa: F401
        except ImportError:
            nx_mod = types.ModuleType("networkx")

            class _MultiDiGraph:
                def __init__(self):
                    self.nodes = {}
                    self.edges = []

                def add_node(self, n, **attrs):
                    self.nodes[n] = attrs

                def add_edge(self, u, v, **attrs):
                    self.edges.append((u, v, attrs))

                def get_edge_data(self, u, v):
                    return None

            nx_mod.MultiDiGraph = _MultiDiGraph
            sys.modules["networkx"] = nx_mod

    if "sentence_transformers" not in sys.modules:
        try:
            import sentence_transformers  # noqa: F401
        except ImportError:
            st_mod = types.ModuleType("sentence_transformers")
            st_mod.SentenceTransformer = MagicMock()
            sys.modules["sentence_transformers"] = st_mod

    if "numpy" not in sys.modules:
        try:
            import numpy  # noqa: F401
        except ImportError:
            sys.modules["numpy"] = types.ModuleType("numpy")

    if "rank_bm25" not in sys.modules:
        try:
            import rank_bm25  # noqa: F401
        except ImportError:
            bm25_mod = types.ModuleType("rank_bm25")
            bm25_mod.BM25Okapi = MagicMock()
            sys.modules["rank_bm25"] = bm25_mod


_install_missing_stubs()

from backend.models import MedicalEntity, ProcessedQuery, QueryType, RetrievalStrategy  # noqa: E402


class _FakeEmbeddingArray:
    def __init__(self, data):
        self._data = data

    def tolist(self):
        return self._data


def test_vector_retriever_cloud_client_hnsw_and_retry():
    import backend.config as cfg

    fake_collection = MagicMock()
    fake_collection.name = "medical_documents"
    fake_collection.count.return_value = 42
    # Fail first upsert attempt, succeed on retry
    fake_collection.upsert.side_effect = [RuntimeError("transient 503"), None]
    fake_collection.query.return_value = {
        "documents": [["Q: What is Metformin?\nA: First-line diabetes drug."]],
        "metadatas": [[{"source": "medquad", "citation": "NIH (MedQuAD)"}]],
        "distances": [[0.15]],
    }

    fake_cloud_client = MagicMock()
    fake_cloud_client.get_or_create_collection.return_value = fake_collection

    fake_chromadb = types.ModuleType("chromadb")
    fake_chromadb.CloudClient = MagicMock(return_value=fake_cloud_client)
    fake_chromadb.HttpClient = MagicMock()
    fake_chromadb.PersistentClient = MagicMock()

    fake_st_instance = MagicMock()
    fake_st_instance.encode.side_effect = lambda texts, **kwargs: (
        _FakeEmbeddingArray([[0.1, 0.2]] * len(texts))
        if isinstance(texts, list)
        else _FakeEmbeddingArray([0.1, 0.2])
    )
    fake_st_cls = MagicMock(return_value=fake_st_instance)

    with patch.dict(sys.modules, {"chromadb": fake_chromadb}), patch(
        "time.sleep", return_value=None
    ):
        import backend.retrievers.vector_retriever as vr_mod

        importlib.reload(vr_mod)
        vr_mod.SentenceTransformer = fake_st_cls

        with patch.object(cfg.settings, "chroma_mode", "cloud"), patch.object(
            cfg.settings, "chroma_api_key", "ck-test-123"
        ), patch.object(cfg.settings, "chroma_tenant", "med-tenant"), patch.object(
            cfg.settings, "chroma_database", "med-db"
        ), patch.object(
            cfg.settings, "chroma_collection_name", "medical_documents"
        ), patch.object(
            cfg.settings, "chroma_batch_size", 500
        ), patch.object(
            cfg.settings, "similarity_threshold", 0.5
        ):
            retriever = vr_mod.VectorRetriever()

            fake_chromadb.CloudClient.assert_called_once_with(
                tenant="med-tenant", database="med-db", api_key="ck-test-123"
            )
            fake_cloud_client.get_or_create_collection.assert_called_once()
            col_meta = fake_cloud_client.get_or_create_collection.call_args.kwargs["metadata"]
            assert col_meta["hnsw:space"] == "cosine"
            assert col_meta["hnsw:M"] == cfg.settings.chroma_hnsw_m

            ok = retriever.add_documents(
                documents=["chunk one"],
                metadatas=[{"source": "medquad", "citation": "NIH"}],
                ids=["medquad_1_c0"],
            )
            assert ok is True
            assert fake_collection.upsert.call_count == 2

            pq = ProcessedQuery(
                original_question="What is Metformin?",
                normalized_question="What is Metformin",
                entities=[],
                query_type=QueryType.DEFINITION,
                suggested_strategy=RetrievalStrategy.VECTOR_ONLY,
            )
            hits = retriever.retrieve(pq, where={"source": "medquad"})
            assert len(hits) == 1
            assert hits[0].metadata["citation"] == "NIH (MedQuAD)"
            assert fake_collection.query.call_args.kwargs["where"] == {"source": "medquad"}

            stats = retriever.get_collection_stats()
            assert stats["mode"] == "cloud"
            assert stats["tenant"] == "med-tenant"
            assert stats["database"] == "med-db"
            assert stats["document_count"] == 42


def test_vector_retriever_http_mode_fallback_without_cloudclient():
    import backend.config as cfg

    fake_collection = MagicMock()
    fake_collection.name = "medical_documents"
    fake_http_client = MagicMock()
    fake_http_client.get_or_create_collection.return_value = fake_collection

    # Simulate chromadb 0.4.x (no CloudClient attribute)
    fake_chromadb = types.ModuleType("chromadb")
    fake_chromadb.HttpClient = MagicMock(return_value=fake_http_client)
    fake_chromadb.PersistentClient = MagicMock()

    fake_st_cls = MagicMock(return_value=MagicMock())

    with patch.dict(sys.modules, {"chromadb": fake_chromadb}):
        import backend.retrievers.vector_retriever as vr_mod

        importlib.reload(vr_mod)
        vr_mod.SentenceTransformer = fake_st_cls

        with patch.object(cfg.settings, "chroma_mode", "cloud"), patch.object(
            cfg.settings, "chroma_host", "chroma.example.com"
        ), patch.object(cfg.settings, "chroma_port", 443), patch.object(
            cfg.settings, "chroma_ssl", True
        ), patch.object(
            cfg.settings, "chroma_api_key", "secret-token"
        ):
            retriever = vr_mod.VectorRetriever()
            assert retriever.collection is fake_collection
            call_kwargs = fake_chromadb.HttpClient.call_args.kwargs
            assert call_kwargs["host"] == "chroma.example.com"
            assert call_kwargs["ssl"] is True
            assert call_kwargs["headers"]["x-chroma-token"] == "secret-token"


def test_kg_retriever_neo4j_schema_batch_unwind_and_citation_query():
    import backend.config as cfg

    fake_session = MagicMock()
    fake_session_ctx = MagicMock()
    fake_session_ctx.__enter__.return_value = fake_session
    fake_session_ctx.__exit__.return_value = False

    # Simulate execute_write invoking the tx callback immediately
    fake_tx = MagicMock()
    fake_session.execute_write.side_effect = lambda fn, *args: fn(fake_tx, *args)

    fake_driver = MagicMock()
    fake_driver.session.return_value = fake_session_ctx

    fake_neo4j = types.ModuleType("neo4j")
    fake_neo4j.GraphDatabase = SimpleNamespace(driver=MagicMock(return_value=fake_driver))

    with patch.dict(sys.modules, {"neo4j": fake_neo4j}):
        import backend.retrievers.kg_retriever as kg_mod

        importlib.reload(kg_mod)

        with patch.object(cfg.settings, "neo4j_enabled", True), patch.object(
            cfg.settings, "neo4j_uri", "neo4j+s://demo.databases.neo4j.io"
        ), patch.object(cfg.settings, "neo4j_database", "neo4j"), patch.object(
            cfg.settings, "neo4j_user", "neo4j"
        ), patch.object(
            cfg.settings, "neo4j_password", "pw"
        ):
            retriever = kg_mod.KnowledgeGraphRetriever(use_neo4j=True)

            assert retriever.use_neo4j is True
            fake_driver.verify_connectivity.assert_called_once()

            # Verify schema constraint + indexes were executed
            executed_cypher = [call.args[0] for call in fake_session.run.call_args_list]
            assert any("CREATE CONSTRAINT entity_name_unique" in c for c in executed_cypher)
            assert any("CREATE INDEX entity_name_lower_idx" in c for c in executed_cypher)
            assert any("CREATE FULLTEXT INDEX entity_fulltext_idx" in c for c in executed_cypher)

            # Batch UNWIND ingestion with predicate sanitization
            ingested = retriever.add_knowledge_batch(
                [
                    (
                        "Metformin",
                        "treated-by / drug",
                        "Type2Diabetes",
                        {"source": "pubmed", "citation": "PMID: 12345678", "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/"},
                    ),
                    (
                        "Insulin",
                        "treats",
                        "Type1Diabetes",
                        {"source": "medquad", "citation": "NIH (MedQuAD)"},
                    ),
                ],
                batch_size=50,
            )
            assert ingested == 2
            tx_queries = [c.args[0] for c in fake_tx.run.call_args_list]
            assert any("UNWIND $rows AS row" in q and "MERGE (s)-[r:TREATED_BY___DRUG]->(o)" in q for q in tx_queries)
            assert any("UNWIND $rows AS row" in q and "MERGE (s)-[r:TREATS]->(o)" in q for q in tx_queries)

            # Query Neo4j and verify citations & deduplication
            fake_session.run.return_value = [
                {
                    "subject": "Metformin",
                    "predicate": "TREATS",
                    "object": "Type2Diabetes",
                    "citation": "PMID: 12345678",
                    "source": "pubmed",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
                    "subj_desc": "",
                    "obj_desc": "Metabolic disorder",
                    "confidence": 0.95,
                }
            ]
            pq = ProcessedQuery(
                original_question="What does Metformin treat?",
                normalized_question="What does Metformin treat",
                entities=[MedicalEntity(text="Metformin", entity_type="DRUG", confidence=0.9)],
                query_type=QueryType.CONTEXTUAL,
                suggested_strategy=RetrievalStrategy.KG_ONLY,
            )
            hits = retriever.query_neo4j(pq.entities, top_k=3)
            assert len(hits) == 1
            assert "[Source: PMID: 12345678]" in hits[0].content
            assert hits[0].metadata["url"] == "https://pubmed.ncbi.nlm.nih.gov/12345678/"
            assert hits[0].confidence == 0.95
