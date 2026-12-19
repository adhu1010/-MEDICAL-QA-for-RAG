"""
Configuration settings for Medical RAG QA System
"""
import os
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    # API Keys
    openai_api_key: Optional[str] = Field(None, env="OPENAI_API_KEY")
    huggingface_api_key: Optional[str] = Field(None, env="HUGGINGFACE_API_KEY")

    # Neo4j Configuration (supports local Neo4j and cloud-managed AuraDB neo4j+s://)
    neo4j_enabled: bool = Field(False, env="NEO4J_ENABLED")
    neo4j_uri: str = Field("bolt://localhost:7687", env="NEO4J_URI")
    neo4j_user: str = Field("neo4j", env="NEO4J_USER")
    neo4j_password: str = Field("password", env="NEO4J_PASSWORD")
    neo4j_database: str = Field("neo4j", env="NEO4J_DATABASE")
    neo4j_max_connection_pool_size: int = Field(50, env="NEO4J_MAX_CONNECTION_POOL_SIZE")
    neo4j_connection_timeout: float = Field(15.0, env="NEO4J_CONNECTION_TIMEOUT")
    neo4j_batch_size: int = Field(500, env="NEO4J_BATCH_SIZE")
    neo4j_fallback_to_networkx: bool = Field(True, env="NEO4J_FALLBACK_TO_NETWORKX")

    # ChromaDB Configuration ("local", "http", or "cloud")
    chroma_mode: str = Field("local", env="CHROMA_MODE")
    chroma_host: Optional[str] = Field(None, env="CHROMA_HOST")
    chroma_port: int = Field(8000, env="CHROMA_PORT")
    chroma_ssl: bool = Field(True, env="CHROMA_SSL")
    chroma_api_key: Optional[str] = Field(None, env="CHROMA_API_KEY")
    chroma_tenant: str = Field("default_tenant", env="CHROMA_TENANT")
    chroma_database: str = Field("default_database", env="CHROMA_DATABASE")
    chroma_collection_name: str = Field("medical_documents", env="CHROMA_COLLECTION_NAME")
    chroma_batch_size: int = Field(500, env="CHROMA_BATCH_SIZE")
    chroma_hnsw_m: int = Field(32, env="CHROMA_HNSW_M")
    chroma_hnsw_construction_ef: int = Field(200, env="CHROMA_HNSW_CONSTRUCTION_EF")
    chroma_hnsw_search_ef: int = Field(100, env="CHROMA_HNSW_SEARCH_EF")

    # Paths
    base_dir: Path = Path(__file__).parent.parent
    data_dir: Path = Field(default_factory=lambda: Path("./data"))
    vector_store_path: Path = Field(
        default_factory=lambda: Path("./vector_store"))
    medquad_path: Path = Field(default_factory=lambda: Path("./data/medquad"))
    pubmed_path: Path = Field(default_factory=lambda: Path("./data/pubmed"))
    umls_path: Path = Field(default_factory=lambda: Path("./data/umls"))
    custom_docs_path: Path = Field(default_factory=lambda: Path("./data/custom"))
    kg_store_path: Path = Field(default_factory=lambda: Path("./data/knowledge_graph.pkl"), env="KG_STORE_PATH")
    log_file: Path = Field(default_factory=lambda: Path("./logs/app.log"))

    # Chunking Settings (word counts tuned to stay under BioBERT's 512-token window)
    chunk_size: int = Field(300, env="CHUNK_SIZE")
    chunk_overlap: int = Field(50, env="CHUNK_OVERLAP")

    # Model Configuration
    embedding_backend: str = Field("auto", env="EMBEDDING_BACKEND")
    embedding_model: str = Field(
        "./models/biobert-base-cased-v1.2", env="EMBEDDING_MODEL")
    embedding_device: Optional[str] = Field(None, env="EMBEDDING_DEVICE")
    normalize_embeddings: bool = Field(True, env="NORMALIZE_EMBEDDINGS")

    # LLM Backend Selection: "auto", "ollama", "openai", "huggingface_api", or "huggingface"
    llm_backend: str = Field("auto", env="LLM_BACKEND")
    openai_base_url: Optional[str] = Field(None, env="OPENAI_BASE_URL")
    openai_model: str = Field("gpt-4o-mini", env="OPENAI_MODEL")
    ai_gateway_api_key: Optional[str] = Field(None, env="AI_GATEWAY_API_KEY")

    # Ollama Configuration (for Meditron and other models)
    ollama_base_url: str = Field(
        "http://localhost:11434", env="OLLAMA_BASE_URL")
    # Medical-specialized model
    ollama_model: str = Field("meditron:7b", env="OLLAMA_MODEL")

    # HuggingFace Configuration (BioGPT fallback)
    llm_model: str = Field("microsoft/BioGPT-Large",
                           env="LLM_MODEL")  # BioGPT fallback
    llm_temperature: float = Field(0.3, env="LLM_TEMPERATURE")
    llm_max_tokens: int = Field(512, env="LLM_MAX_TOKENS")

    # Offline settings
    transformers_offline: bool = Field(False, env="TRANSFORMERS_OFFLINE")

    # Retrieval Settings
    top_k_vector: int = Field(5, env="TOP_K_VECTOR")
    
    # Preprocessing
    enable_umls_linker: bool = Field(False, env="ENABLE_UMLS_LINKER")
    top_k_kg: int = Field(3, env="TOP_K_KG")
    similarity_threshold: float = Field(0.5, env="SIMILARITY_THRESHOLD")

    # Safety Settings
    enable_safety_reflection: bool = Field(
        True, env="ENABLE_SAFETY_REFLECTION")
    enable_content_filter: bool = Field(True, env="ENABLE_CONTENT_FILTER")

    # Application Settings
    app_host: str = Field("0.0.0.0", env="APP_HOST")
    app_port: int = Field(8000, env="APP_PORT")
    debug_mode: bool = Field(True, env="DEBUG_MODE")
    log_level: str = Field("INFO", env="LOG_LEVEL")

    # CORS Settings
    cors_origins: list[str] = [
        "http://localhost:3000", "http://localhost:8000"]

    class Config:
        env_file = str(Path(__file__).parent.parent / ".env")
        env_file_encoding = "utf-8"
        case_sensitive = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        is_serverless = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
        if is_serverless and str(self.log_file).startswith("./logs"):
            self.log_file = Path("/tmp/app.log")
        # Create writable directories when possible (Vercel bundle root is read-only)
        for path_to_mk in (
            self.data_dir if not is_serverless else None,
            self.vector_store_path if (not is_serverless and str(self.chroma_mode).lower() == "local") else None,
            self.log_file.parent,
        ):
            if path_to_mk is not None:
                try:
                    path_to_mk.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass


# Global settings instance
settings = Settings()


# Agent Configuration
class AgentConfig:
    """Configuration for the agent decision-making"""

    # Query type detection keywords
    DEFINITION_KEYWORDS = ["what is", "define",
                           "definition", "meaning of", "explain"]
    CONTEXTUAL_KEYWORDS = ["how", "why", "best",
                           "recommend", "side effect", "treatment"]
    COMPLEX_KEYWORDS = ["compare", "difference",
                        "multiple", "combination", "interact"]

    # Retrieval strategies
    STRATEGY_KG_ONLY = "kg_only"
    STRATEGY_VECTOR_ONLY = "vector_only"
    STRATEGY_SPARSE_ONLY = "sparse_only"
    STRATEGY_DENSE_SPARSE = "dense_sparse"
    STRATEGY_HYBRID = "hybrid"  # Legacy: KG + Dense
    STRATEGY_FULL_HYBRID = "full_hybrid"  # KG + Dense + Sparse

    # Confidence thresholds
    KG_CONFIDENCE_THRESHOLD = 0.8
    VECTOR_CONFIDENCE_THRESHOLD = 0.7
    SPARSE_CONFIDENCE_THRESHOLD = 0.6

    # Fallback threshold - if combined confidence < 50%, retry with FULL_HYBRID
    FALLBACK_CONFIDENCE_THRESHOLD = 0.5
    ENABLE_HYBRID_FALLBACK = True  # Enable automatic fallback to hybrid strategy

    # Fusion weights (for weighted fusion method)
    # Adjusted to give more weight to vector results while maintaining balance
    FUSION_WEIGHT_KG = 0.4
    FUSION_WEIGHT_VECTOR = 0.5  # Increased from 0.3 to 0.5
    FUSION_WEIGHT_SPARSE = 0.1  # Decreased from 0.2 to 0.1

    # RRF constant for Reciprocal Rank Fusion
    RRF_K = 60  # Standard value used in literature


agent_config = AgentConfig()
