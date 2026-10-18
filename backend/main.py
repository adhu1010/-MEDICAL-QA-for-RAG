"""
Main FastAPI application for Medical RAG QA System
"""
from backend.utils import LoggerSetup, TTLCache, format_sources
from backend.safety import get_safety_reflector
from backend.generators import get_answer_generator
from backend.agents import get_agent_controller, get_react_agent
from backend.preprocessing import get_query_preprocessor
from backend.models import (
    MedicalQuery, MedicalAnswer, HealthResponse,
    ProcessedQuery, UserMode, FusedEvidence, SafetyCheck
)
from backend.config import settings
from loguru import logger
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
import json
import os
import sys
import warnings
import threading

# Fix pydantic and ChromaDB compatibility issues before any imports
os.environ["CHROMADB_DISABLE_TELEMETRY"] = "true"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
warnings.filterwarnings('ignore', category=DeprecationWarning)
warnings.filterwarnings('ignore', category=UserWarning, module='chromadb')


# Setup logging
LoggerSetup.setup(log_file=str(settings.log_file), level=settings.log_level)
logger.info("Starting Medical RAG QA System")

# Create FastAPI app
app = FastAPI(
    title="Medical RAG QA System",
    description="Agentic Retrieval-Augmented Generation for Medical Question Answering",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc"
)

# Add CORS middleware (allow all origins for development)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow all origins including file:// protocol
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize components eagerly at startup
query_preprocessor = None
agent_controller = None
answer_generator = None
safety_reflector = None
react_agent = None
_initialization_lock = threading.Lock()
response_cache = TTLCache[MedicalAnswer](
    max_size=settings.cache_max_entries,
    ttl_seconds=settings.cache_ttl_seconds,
)


def initialize_all_components():
    """Initialize ALL components at startup (not lazy loading)"""
    global query_preprocessor, agent_controller, answer_generator, safety_reflector, react_agent

    if query_preprocessor is not None:
        return

    with _initialization_lock:
        if query_preprocessor is not None:
            return

        logger.info("🔧 Initializing all system components...")

        logger.info("📝 Loading query preprocessor (with scispaCy model)...")
        initialized_preprocessor = get_query_preprocessor()
        logger.info("✅ Query preprocessor loaded")

        logger.info(
            "🤖 Loading agent controller (with retrievers: BioBERT, BM25, KG)...")
        initialized_agent = get_agent_controller()
        logger.info("✅ Agent controller loaded")

        logger.info("💬 Loading answer generator (BioGPT model)...")
        initialized_generator = get_answer_generator()
        logger.info("✅ Answer generator loaded")

        logger.info("🧠 Loading ReAct Agent (Meditron/LangChain)...")
        initialized_react_agent = get_react_agent(initialized_generator)
        logger.info("✅ ReAct Agent loaded")

        logger.info("🛡️  Loading safety reflector...")
        initialized_reflector = get_safety_reflector()
        logger.info("✅ Safety reflector loaded")

        query_preprocessor = initialized_preprocessor
        agent_controller = initialized_agent
        answer_generator = initialized_generator
        react_agent = initialized_react_agent
        safety_reflector = initialized_reflector

        logger.info("🎉 All components initialized successfully!")


def get_components():
    """Get pre-initialized components"""
    global query_preprocessor, agent_controller, answer_generator, safety_reflector

    if query_preprocessor is None:
        # This also makes TestClient and ASGI deployments that do not execute
        # lifespan events behave consistently with the normal Uvicorn path.
        initialize_all_components()

    return query_preprocessor, agent_controller, answer_generator, safety_reflector, react_agent


def _response_cache_key(query: MedicalQuery) -> str:
    normalized = " ".join(query.question.lower().split())
    return f"{query.mode.value}:{normalized}"


def _abstention_is_safe(answer: str) -> bool:
    return "don't have enough reliable evidence" in answer.lower()


def _process_question(query: MedicalQuery) -> MedicalAnswer:
    """Run the blocking RAG pipeline outside FastAPI's event loop."""
    preprocessor, agent, generator, reflector, react_agent_instance = get_components()
    processed_query = preprocessor.process_query(query)

    final_mode = (
        processed_query.detected_mode
        if query.mode == UserMode.AUTO
        else query.mode
    )

    fused_evidence: FusedEvidence | None = None
    if getattr(react_agent_instance, "enabled", False):
        generated_answer = react_agent_instance.run(processed_query, mode=final_mode)
        fused_evidence = getattr(react_agent_instance, "_last_fused_evidence", None)
    else:
        # The standard path executes retrieval exactly once and reuses the
        # shared generator. ReAct remains available only for explicit Ollama use.
        fused_evidence = agent.execute(processed_query)
        generated_answer = generator.generate(
            processed_query,
            fused_evidence,
            mode=final_mode,
        )

    evidence_texts = (
        [ev.content for ev in fused_evidence.evidences]
        if fused_evidence is not None
        else (generated_answer.evidence_texts or [])
    )
    query_entities = [entity.text for entity in processed_query.entities]
    safety_check = reflector.validate(
        generated_answer,
        evidence_texts,
        is_patient_mode=(final_mode == UserMode.PATIENT),
        query_entities=query_entities,
    )

    if not safety_check.is_safe:
        logger.warning(f"Safety issues detected: {safety_check.issues}")
        if fused_evidence is not None:
            regenerated = reflector.generate_safe_answer_without_citations(
                processed_query,
                fused_evidence,
                final_mode,
                generated_answer,
            )
            regenerated.evidence_texts = evidence_texts
            regenerated.metadata.update(generated_answer.metadata)
            regenerated.metadata["safety_regeneration"] = True
            generated_answer = regenerated

            safety_check = reflector.validate(
                generated_answer,
                evidence_texts,
                is_patient_mode=(final_mode == UserMode.PATIENT),
                query_entities=query_entities,
            )

        if not safety_check.is_safe:
            generated_answer = reflector.apply_corrections(
                generated_answer,
                safety_check,
            )
            if _abstention_is_safe(generated_answer.answer):
                safety_check = SafetyCheck(
                    is_safe=True,
                    issues=["Abstained because the answer was not fully supported"],
                    suggestions=[],
                    claim_coverage=0.0,
                )
            else:
                safety_check = reflector.validate(
                    generated_answer,
                    evidence_texts,
                    is_patient_mode=(final_mode == UserMode.PATIENT),
                    query_entities=query_entities,
                )

    generated_metadata = generated_answer.metadata or {}
    suggested_strategy = processed_query.suggested_strategy.value
    if fused_evidence is not None:
        retrieval_metadata = fused_evidence.metadata or {}
        actual_strategy = retrieval_metadata.get(
            "fallback_strategy",
            retrieval_metadata.get("selected_strategy", suggested_strategy),
        )
        initial_strategy = retrieval_metadata.get(
            "original_strategy",
            retrieval_metadata.get("selected_strategy", suggested_strategy),
        )
    else:
        actual_strategy = generated_metadata.get("retrieval_strategy", suggested_strategy)
        initial_strategy = actual_strategy

    if "." in str(initial_strategy):
        initial_strategy = str(initial_strategy).split(".")[-1]

    metadata = {
        "retrieval_strategy": actual_strategy,
        "initial_strategy": initial_strategy,
        "entities_found": len(processed_query.entities),
        "entities_list": query_entities,
        "evidence_count": len(evidence_texts),
        "query_type": processed_query.query_type.value,
        "detected_mode": final_mode.value,
        "user_provided_mode": query.mode.value,
        "safety_issues": safety_check.issues if not safety_check.is_safe else [],
        "claim_coverage": safety_check.claim_coverage,
        "cache_hit": False,
        **generated_metadata,
    }
    if fused_evidence is not None:
        metadata["support_score"] = fused_evidence.metadata.get(
            "support_score", fused_evidence.combined_confidence
        )
        for key in (
            "fallback_applied",
            "original_strategy",
            "fallback_strategy",
            "pre_fusion_confidence",
            "retrieval_cache_hit",
        ):
            if key in fused_evidence.metadata:
                metadata[key] = fused_evidence.metadata[key]

    return MedicalAnswer(
        question=query.question,
        answer=generated_answer.answer,
        mode=final_mode,
        sources=generated_answer.sources,
        confidence=generated_answer.confidence,
        safety_validated=safety_check.is_safe,
        metadata=metadata,
    )


async def _stream_answer(answer: MedicalAnswer):
    """Stream an already validated answer in small SSE chunks."""
    text = answer.answer
    chunk_size = 96
    for offset in range(0, len(text), chunk_size):
        yield f"data: {json.dumps({'delta': text[offset:offset + chunk_size]})}\n\n"
    yield f"event: complete\ndata: {answer.model_dump_json()}\n\n"


@app.get("/", tags=["Root"])
async def root():
    """Root endpoint"""
    return {
        "message": "Medical RAG QA System API",
        "version": "1.0.0",
        "docs": "/docs"
    }


@app.get("/api/health", response_model=HealthResponse, tags=["Health"])
async def health_check():
    """
    Health check endpoint to verify system status
    """
    components = {
        "preprocessor": "ready" if query_preprocessor else "not initialized",
        "agent": "ready" if agent_controller else "not initialized",
        "generator": "ready" if answer_generator else "not initialized",
        "safety_reflector": "ready" if safety_reflector else "not initialized",
        "react_agent": "ready" if react_agent else "not initialized",
    }

    return HealthResponse(
        status="healthy",
        version="1.0.0",
        components=components
    )


@app.post("/api/ask", response_model=MedicalAnswer, tags=["Query"])
async def ask_medical_question(query: MedicalQuery):
    """
    Main endpoint: Ask a medical question and get an answer

    Pipeline:
    1. Preprocess query (NER, entity extraction)
    2. Agent decides retrieval strategy
    3. Retrieve evidence from vector DB and/or KG
    4. Generate answer with LLM
    5. Validate with safety reflector
    6. Return formatted answer
    """
    try:
        logger.info(f"Received question: {query.question} (mode: {query.mode})")
        cache_key = _response_cache_key(query)
        if settings.enable_response_cache:
            cached = response_cache.get(cache_key)
            if cached is not None:
                cached_response = cached.model_copy(deep=True)
                cached_response.metadata["cache_hit"] = True
                return cached_response

        final_answer = await run_in_threadpool(_process_question, query)
        if settings.enable_response_cache:
            response_cache.set(cache_key, final_answer.model_copy(deep=True))
        logger.info(f"Returning answer with confidence {final_answer.confidence:.2f}")
        return final_answer
    except Exception as e:
        logger.error(f"Error processing question: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Error processing your question: {e}")


@app.post("/api/ask/stream", tags=["Query"])
async def stream_medical_question(query: MedicalQuery):
    """Return a validated answer as Server-Sent Events.

    Validation completes before the first chunk is emitted, so streaming does
    not bypass the hallucination and safety gates.
    """
    if not settings.enable_streaming:
        raise HTTPException(status_code=404, detail="Streaming is disabled")
    answer = await ask_medical_question(query)
    return StreamingResponse(
        _stream_answer(answer),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/preprocess", response_model=ProcessedQuery, tags=["Query"])
async def preprocess_query(query: MedicalQuery):
    """
    Preprocess a query to extract entities and determine query type
    (useful for debugging and analysis)
    """
    try:
        preprocessor, _, _, _, _ = get_components()
        processed = await run_in_threadpool(preprocessor.process_query, query)
        return processed
    except Exception as e:
        logger.error(f"Error preprocessing query: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/stats", tags=["Statistics"])
async def get_statistics():
    """
    Get system statistics
    """
    try:
        _, agent, _, _, _ = get_components()

        # Get vector store stats
        vector_stats = await run_in_threadpool(
            agent.vector_retriever.get_collection_stats
        )

        return {
            "vector_store": vector_stats,
            "knowledge_graph": {
                "nodes": len(agent.kg_retriever.graph.nodes) if agent.kg_retriever.graph else 0,
                "edges": len(agent.kg_retriever.graph.edges) if agent.kg_retriever.graph else 0
            }
        }
    except Exception as e:
        logger.error(f"Error getting statistics: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.on_event("startup")
async def startup_event():
    """Run on application startup"""
    logger.info("\n" + "="*60)
    logger.info("🚀 Medical RAG QA System - Starting Up")
    logger.info("="*60)
    logger.info(f"Debug mode: {settings.debug_mode}")
    logger.info(f"CORS origins: {settings.cors_origins}")
    logger.info("")

    # Optional integrations can be lazy-loaded on the first request to reduce
    # process startup time. The default keeps the service ready before health
    # checks pass.
    if settings.eager_startup:
        try:
            initialize_all_components()
        except Exception as exc:
            logger.exception(f"Optional startup component failed: {exc}")
    else:
        logger.info("EAGER_STARTUP is disabled; deferring component initialization")

    logger.info("")
    logger.info("="*60)
    logger.info("🎉 System Ready - All Components Loaded!")
    logger.info("="*60)


@app.on_event("shutdown")
async def shutdown_event():
    """Run on application shutdown"""
    logger.info("Application shutting down")

    # Close connections
    if agent_controller:
        agent_controller.kg_retriever.close()

    logger.info("Shutdown complete")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.debug_mode,
        log_level=settings.log_level.lower()
    )
