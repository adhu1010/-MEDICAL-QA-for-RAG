"""Configuration settings for the Medical RAG QA system.

All relative paths are resolved from the application directory instead of the
process working directory.  This keeps the API working when it is started by
Uvicorn, Docker, a test runner, or the frontend development script.
"""
from pathlib import Path
from typing import ClassVar, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
        validate_default=True,
    )

    project_root: ClassVar[Path] = PROJECT_ROOT

    # API Keys
    openai_api_key: Optional[str] = Field(None, validation_alias="OPENAI_API_KEY")
    huggingface_api_key: Optional[str] = Field(None, validation_alias="HUGGINGFACE_API_KEY")

    # Neo4j Configuration
    neo4j_enabled: bool = Field(False, validation_alias="NEO4J_ENABLED")
    neo4j_uri: str = Field("bolt://localhost:7687", validation_alias="NEO4J_URI")
    neo4j_user: str = Field("neo4j", validation_alias="NEO4J_USER")
    neo4j_password: str = Field("password", validation_alias="NEO4J_PASSWORD")

    # Paths. Relative values are intentionally anchored to PROJECT_ROOT.
    data_dir: Path = Field(Path("data"), validation_alias="DATA_DIR")
    vector_store_path: Path = Field(
        Path("vector_store"), validation_alias="VECTOR_STORE_PATH")
    medquad_path: Path = Field(Path("data/medquad"), validation_alias="MEDQUAD_PATH")
    pubmed_path: Path = Field(Path("data/pubmed"), validation_alias="PUBMED_PATH")
    umls_path: Path = Field(Path("data/umls"), validation_alias="UMLS_PATH")
    log_file: Path = Field(Path("logs/app.log"), validation_alias="LOG_FILE")

    # Model Configuration
    embedding_model: str = Field(
        "./models/biobert-base-cased-v1.2", validation_alias="EMBEDDING_MODEL")

    # LLM Backend Selection: "fallback", "ollama", "huggingface", or "openai"
    # The deterministic fallback is the zero-setup default.
    llm_backend: str = Field("fallback", validation_alias="LLM_BACKEND")

    # Ollama Configuration (for Meditron and other models)
    ollama_base_url: str = Field(
        "http://localhost:11434", validation_alias="OLLAMA_BASE_URL")
    # Medical-specialized model
    ollama_model: str = Field("meditron:7b", validation_alias="OLLAMA_MODEL")

    # HuggingFace Configuration (BioGPT fallback)
    llm_model: str = Field("microsoft/BioGPT-Large",
                           validation_alias="LLM_MODEL")  # BioGPT fallback
    llm_temperature: float = Field(0.0, validation_alias="LLM_TEMPERATURE")
    llm_max_tokens: int = Field(128, validation_alias="LLM_MAX_TOKENS")

    # Offline settings
    transformers_offline: bool = Field(False, validation_alias="TRANSFORMERS_OFFLINE")

    # Retrieval Settings
    top_k_vector: int = Field(3, validation_alias="TOP_K_VECTOR")

    # Preprocessing
    enable_umls_linker: bool = Field(False, validation_alias="ENABLE_UMLS_LINKER")
    top_k_kg: int = Field(2, validation_alias="TOP_K_KG")
    similarity_threshold: float = Field(0.65, validation_alias="SIMILARITY_THRESHOLD")

    # Response and retrieval performance
    answer_min_support_score: float = Field(
        0.55, validation_alias="ANSWER_MIN_SUPPORT_SCORE")
    retrieval_workers: int = Field(3, validation_alias="RETRIEVAL_WORKERS")
    enable_response_cache: bool = Field(True, validation_alias="ENABLE_RESPONSE_CACHE")
    cache_ttl_seconds: int = Field(300, validation_alias="CACHE_TTL_SECONDS")
    cache_max_entries: int = Field(256, validation_alias="CACHE_MAX_ENTRIES")
    enable_streaming: bool = Field(True, validation_alias="ENABLE_STREAMING")
    eager_startup: bool = Field(True, validation_alias="EAGER_STARTUP")

    # Safety Settings
    enable_safety_reflection: bool = Field(
        True, validation_alias="ENABLE_SAFETY_REFLECTION")
    enable_content_filter: bool = Field(True, validation_alias="ENABLE_CONTENT_FILTER")

    # Application Settings
    app_host: str = Field("0.0.0.0", validation_alias="APP_HOST")
    app_port: int = Field(8000, validation_alias="APP_PORT")
    debug_mode: bool = Field(True, validation_alias="DEBUG_MODE")
    log_level: str = Field("INFO", validation_alias="LOG_LEVEL")

    # CORS Settings
    cors_origins: list[str] = [
        "http://localhost:3000", "http://localhost:8000"]

    @field_validator(
        "data_dir",
        "vector_store_path",
        "medquad_path",
        "pubmed_path",
        "umls_path",
        "log_file",
        mode="before",
    )
    @classmethod
    def resolve_project_path(cls, value: Path | str) -> Path:
        """Resolve a configured path relative to the project root."""
        path = Path(value).expanduser()
        return path if path.is_absolute() else cls.project_root / path

    @field_validator("embedding_model", "llm_model", mode="after")
    @classmethod
    def resolve_local_model_path(cls, value: str) -> str:
        """Anchor explicit local model paths without changing hub model IDs."""
        if value.startswith("./") or value.startswith("../"):
            return str((cls.project_root / value).resolve())
        return value

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Create directories if they don't exist
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.vector_store_path.mkdir(parents=True, exist_ok=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)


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
