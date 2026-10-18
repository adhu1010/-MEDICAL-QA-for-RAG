"""Agent controller for capability-aware, evidence-focused retrieval."""

from concurrent.futures import ThreadPoolExecutor
import re
from typing import Callable, Dict, List, Optional, Set
from loguru import logger

from backend.models import (
    ProcessedQuery, RetrievedEvidence, FusedEvidence,
    RetrievalStrategy
)
from backend.config import agent_config, settings
from backend.retrievers import get_vector_retriever, get_kg_retriever, get_sparse_retriever
from backend.utils import TTLCache, calculate_weighted_confidence


class AgentController:
    """
    Agentic decision layer that orchestrates retrieval strategy
    """

    def __init__(self):
        """Initialize agent with retrievers"""
        self.vector_retriever = get_vector_retriever()
        self.kg_retriever = get_kg_retriever()
        self.sparse_retriever = get_sparse_retriever()
        self._retrieval_cache = TTLCache[FusedEvidence](
            max_size=settings.cache_max_entries,
            ttl_seconds=settings.cache_ttl_seconds,
        )
        logger.info(
            "Agent controller initialized with dense, sparse, and KG retrievers")

    @property
    def vector_available(self) -> bool:
        return getattr(self.vector_retriever, "collection", None) is not None

    @property
    def sparse_available(self) -> bool:
        return getattr(self.sparse_retriever, "bm25", None) is not None

    @property
    def kg_available(self) -> bool:
        return bool(
            getattr(self.kg_retriever, "graph", None) is not None
            or getattr(self.kg_retriever, "neo4j_driver", None) is not None
        )

    def decide_strategy(self, query: ProcessedQuery) -> RetrievalStrategy:
        """
        Decide the optimal retrieval strategy

        Args:
            query: ProcessedQuery object

        Returns:
            RetrievalStrategy
        """
        # Use the query type as a baseline, then remove unavailable retrievers.
        # This prevents a dense-only attempt followed by an unnecessary hybrid
        # retry when the optional embedding stack is not installed.
        if query.query_type.value == "definition" and query.entities and self.kg_available:
            strategy = RetrievalStrategy.KG_ONLY
        elif query.query_type.value == "complex":
            if self.kg_available and self.sparse_available:
                strategy = RetrievalStrategy.FULL_HYBRID
            elif self.vector_available and self.sparse_available:
                strategy = RetrievalStrategy.DENSE_SPARSE
            elif self.vector_available and self.kg_available:
                strategy = RetrievalStrategy.HYBRID
            elif self.sparse_available:
                strategy = RetrievalStrategy.SPARSE_ONLY
            elif self.kg_available:
                strategy = RetrievalStrategy.KG_ONLY
            else:
                strategy = RetrievalStrategy.VECTOR_ONLY
        elif len(query.entities) >= 2 and self.kg_available and self.vector_available:
            strategy = RetrievalStrategy.HYBRID
        elif self.vector_available:
            strategy = RetrievalStrategy.VECTOR_ONLY
        elif self.sparse_available:
            strategy = RetrievalStrategy.SPARSE_ONLY
        elif self.kg_available:
            strategy = RetrievalStrategy.KG_ONLY
        else:
            strategy = query.suggested_strategy

        logger.info(f"Agent decided on strategy: {strategy}")
        return strategy

    def _retrieve_parallel(
        self,
        query: ProcessedQuery,
        retrievers: Dict[str, Callable[[ProcessedQuery], List[RetrievedEvidence]]],
    ) -> List[RetrievedEvidence]:
        """Run independent retrievers concurrently and preserve source order."""
        if not retrievers:
            return []
        if len(retrievers) == 1:
            return next(iter(retrievers.values()))(query)

        results: Dict[str, List[RetrievedEvidence]] = {}
        workers = max(1, min(settings.retrieval_workers, len(retrievers)))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                name: executor.submit(retrieve, query)
                for name, retrieve in retrievers.items()
            }
            for name, future in futures.items():
                try:
                    results[name] = future.result()
                except Exception as exc:
                    logger.warning(f"{name} retrieval failed: {exc}")
                    results[name] = []

        evidences: List[RetrievedEvidence] = []
        for name in retrievers:
            evidences.extend(results.get(name, []))
        return evidences

    def _reciprocal_rank_fusion(
        self,
        evidences: List[RetrievedEvidence],
        k: int = 60
    ) -> List[RetrievedEvidence]:
        """
        Apply Reciprocal Rank Fusion to combine rankings from different retrievers

        Args:
            evidences: List of evidences from different sources
            k: RRF constant (default 60, standard value)

        Returns:
            Re-ranked list of evidences
        """
        # Group by source type
        source_groups = {}
        for evidence in evidences:
            source_type = evidence.source_type
            if source_type not in source_groups:
                source_groups[source_type] = []
            source_groups[source_type].append(evidence)

        # Sort each group by confidence (original ranking)
        for source_type in source_groups:
            source_groups[source_type].sort(
                key=lambda x: x.confidence, reverse=True)

        # Calculate RRF scores
        rrf_scores = {}

        for source_type, source_evidences in source_groups.items():
            for rank, evidence in enumerate(source_evidences):
                # Use content as unique identifier
                doc_id = evidence.content

                # RRF formula: 1 / (k + rank)
                rrf_score = 1.0 / (k + rank + 1)

                if doc_id in rrf_scores:
                    rrf_scores[doc_id]['score'] += rrf_score
                    # Keep the MAXIMUM original confidence across sources
                    rrf_scores[doc_id]['max_confidence'] = max(
                        rrf_scores[doc_id]['max_confidence'],
                        evidence.confidence
                    )
                else:
                    rrf_scores[doc_id] = {
                        'score': rrf_score,
                        'evidence': evidence,
                        'max_confidence': evidence.confidence  # Preserve original
                    }

        # Sort by RRF score
        ranked = sorted(rrf_scores.values(),
                        key=lambda x: x['score'], reverse=True)

        # CRITICAL FIX: Use maximum original confidence instead of tiny RRF scores
        # This prevents RRF from destroying confidence for answer generation
        result = []
        for item in ranked:
            evidence = item['evidence']
            # Use the max original confidence, not the RRF ranking score
            evidence.confidence = item['max_confidence']
            result.append(evidence)

        logger.info(
            f"Applied RRF fusion to {len(result)} unique documents (preserving original confidence)")
        return result

    def retrieve_with_strategy(
        self,
        query: ProcessedQuery,
        strategy: RetrievalStrategy
    ) -> List[RetrievedEvidence]:
        """
        Execute retrieval based on chosen strategy

        Args:
            query: ProcessedQuery
            strategy: Chosen retrieval strategy

        Returns:
            Combined list of evidences
        """
        evidences = []

        if strategy == RetrievalStrategy.KG_ONLY:
            # Only knowledge graph
            logger.info("Executing KG-only retrieval")
            evidences = self.kg_retriever.retrieve(query)

        elif strategy == RetrievalStrategy.VECTOR_ONLY:
            # Only dense vector search
            logger.info("Executing dense vector-only retrieval")
            evidences = self.vector_retriever.retrieve(query)

        elif strategy == RetrievalStrategy.SPARSE_ONLY:
            # Only sparse (BM25) search
            logger.info("Executing sparse BM25-only retrieval")
            evidences = self.sparse_retriever.retrieve(query)

        elif strategy == RetrievalStrategy.DENSE_SPARSE:
            # Dense + Sparse hybrid
            logger.info("Executing dense+sparse hybrid retrieval")
            evidences = self._retrieve_parallel(
                query,
                {
                    **({"vector": self.vector_retriever.retrieve} if self.vector_available else {}),
                    **({"sparse": self.sparse_retriever.retrieve} if self.sparse_available else {}),
                },
            )

        elif strategy == RetrievalStrategy.HYBRID:
            # Legacy: KG + Dense vector
            logger.info("Executing hybrid retrieval (KG + dense)")
            evidences = self._retrieve_parallel(
                query,
                {
                    **({"kg": self.kg_retriever.retrieve} if self.kg_available else {}),
                    **({"vector": self.vector_retriever.retrieve} if self.vector_available else {}),
                },
            )

        elif strategy == RetrievalStrategy.FULL_HYBRID:
            # All three: KG + Dense + Sparse
            logger.info(
                "Executing full hybrid retrieval (KG + dense + sparse)")
            evidences = self._retrieve_parallel(
                query,
                {
                    **({"kg": self.kg_retriever.retrieve} if self.kg_available else {}),
                    **({"vector": self.vector_retriever.retrieve} if self.vector_available else {}),
                    **({"sparse": self.sparse_retriever.retrieve} if self.sparse_available else {}),
                },
            )

        logger.info(f"Retrieved {len(evidences)} total evidences")
        return evidences

    @staticmethod
    def _deduplicate_evidences(
        evidences: List[RetrievedEvidence],
    ) -> List[RetrievedEvidence]:
        """Remove duplicate content while retaining the strongest evidence."""
        by_content: Dict[str, RetrievedEvidence] = {}
        for evidence in evidences:
            key = re.sub(r"\s+", " ", evidence.content.strip().lower())
            previous = by_content.get(key)
            if previous is None or evidence.confidence > previous.confidence:
                by_content[key] = evidence
        return list(by_content.values())

    def fuse_evidence(
        self,
        evidences: List[RetrievedEvidence],
        query: ProcessedQuery
    ) -> FusedEvidence:
        """
        Fuse and rank evidence from multiple sources using RRF

        Args:
            evidences: List of retrieved evidences
            query: Original processed query

        Returns:
            FusedEvidence with ranked results
        """
        if not evidences:
            return FusedEvidence(
                evidences=[],
                combined_confidence=0.0,
                fusion_method="none"
            )

        # Separate by source type
        kg_evidences = [e for e in evidences if e.source_type == "kg"]
        vector_evidences = [e for e in evidences if e.source_type == "vector"]
        sparse_evidences = [e for e in evidences if e.source_type == "sparse"]

        # Skip fusion if no evidences at all
        if not kg_evidences and not vector_evidences and not sparse_evidences:
            logger.warning("No evidences from any source")
            return FusedEvidence(
                evidences=[],
                combined_confidence=0.0,
                fusion_method="none",
                metadata={}
            )

        # Count how many source types are present
        active_sources = sum([
            bool(kg_evidences),
            bool(vector_evidences),
            bool(sparse_evidences)
        ])

        # Determine fusion method
        if sparse_evidences and vector_evidences:
            # Use Reciprocal Rank Fusion (RRF) for dense+sparse
            fusion_method = "reciprocal_rank_fusion"
            evidences = self._reciprocal_rank_fusion(evidences)
        elif active_sources == 1:
            # Single source: no weight penalization needed
            # Weights are only meaningful when blending multiple sources
            fusion_method = "single_source"
            evidences.sort(key=lambda x: x.confidence, reverse=True)
            logger.info(
                f"Single source retrieval - preserving original confidence")
        else:
            # Use weighted fusion for multi-source combinations (e.g., KG + Vector)
            fusion_method = "weighted_fusion"

            # Apply fusion weights only to non-empty sources
            if kg_evidences:
                for evidence in kg_evidences:
                    evidence.confidence *= agent_config.FUSION_WEIGHT_KG
                logger.info(
                    f"Applied KG weight to {len(kg_evidences)} evidences")

            if vector_evidences:
                for evidence in vector_evidences:
                    evidence.confidence *= agent_config.FUSION_WEIGHT_VECTOR
                logger.info(
                    f"Applied Vector weight to {len(vector_evidences)} evidences")

            if sparse_evidences:
                # When dense retrieval is unavailable (the default offline
                # mode), sparse evidence is the primary document source. Do
                # not apply the multi-source penalty intended for a full
                # dense+sparse blend.
                sparse_weight = (
                    1.0 if not vector_evidences
                    else getattr(agent_config, 'FUSION_WEIGHT_SPARSE', 0.5)
                )
                for evidence in sparse_evidences:
                    evidence.confidence *= sparse_weight
                logger.info(
                    f"Applied Sparse weight ({sparse_weight}) to "
                    f"{len(sparse_evidences)} evidences")

            # Sort by adjusted confidence
            evidences.sort(key=lambda x: x.confidence, reverse=True)

        # Calculate combined confidence using top-N evidences
        # Using average of ALL evidences dilutes confidence when many low-relevance
        # results are returned. Instead, use the mean of top-3 for a stable signal.
        if evidences:
            top_confidences = sorted(
                [e.confidence for e in evidences], reverse=True
            )[:3]  # Top 3 most confident results
            combined_confidence = sum(top_confidences) / len(top_confidences)
        else:
            combined_confidence = 0.0

        support_score = self._calculate_support_score(evidences, query)
        combined_confidence = min(combined_confidence, support_score)

        logger.info(
            f"Fused evidence: {len(kg_evidences)} KG + {len(vector_evidences)} dense + "
            f"{len(sparse_evidences)} sparse, combined confidence: {combined_confidence:.2f}, "
            f"support score: {support_score:.2f}"
        )

        return FusedEvidence(
            evidences=evidences,
            combined_confidence=combined_confidence,
            fusion_method=fusion_method,
            metadata={"support_score": round(support_score, 4)},
        )

    def _calculate_support_score(
        self,
        evidences: List[RetrievedEvidence],
        query: ProcessedQuery,
    ) -> float:
        """Estimate factual support separately from raw retrieval confidence."""
        if not evidences:
            return 0.0

        top_evidences = evidences[:3]
        top_confidence = max(evidence.confidence for evidence in top_evidences)
        content = " ".join(evidence.content.lower() for evidence in top_evidences)
        entities = [entity.text.lower() for entity in query.entities if len(entity.text) > 2]
        entity_coverage = (
            sum(entity in content for entity in entities) / len(entities)
            if entities else 0.5
        )
        query_tokens = {
            token for token in re.findall(r"[a-z0-9]+", query.normalized_question.lower())
            if len(token) > 2
        }
        content_tokens = set(re.findall(r"[a-z0-9]+", content))
        lexical_overlap = (
            len(query_tokens & content_tokens) / len(query_tokens)
            if query_tokens else 0.0
        )
        source_count = len({e.source_type for e in top_evidences})
        source_agreement = min(1.0, source_count / 2.0)

        return min(
            1.0,
            0.45 * top_confidence
            + 0.25 * entity_coverage
            + 0.20 * lexical_overlap
            + 0.10 * source_agreement,
        )

    def _fallback_strategy(
        self,
        strategy: RetrievalStrategy,
        query: ProcessedQuery,
    ) -> Optional[RetrievalStrategy]:
        """Return only a fallback that adds an available source."""
        if strategy == RetrievalStrategy.VECTOR_ONLY and self.sparse_available:
            return RetrievalStrategy.SPARSE_ONLY
        if strategy == RetrievalStrategy.KG_ONLY and self.sparse_available:
            return RetrievalStrategy.SPARSE_ONLY
        if strategy == RetrievalStrategy.SPARSE_ONLY and self.kg_available and query.entities:
            return RetrievalStrategy.KG_ONLY
        if strategy in {RetrievalStrategy.HYBRID, RetrievalStrategy.DENSE_SPARSE}:
            if self.kg_available and self.sparse_available:
                return RetrievalStrategy.FULL_HYBRID
        return None

    def execute(self, query: ProcessedQuery) -> FusedEvidence:
        """
        Main execution pipeline: decide strategy -> retrieve -> fuse

        Includes intelligent fallback: if confidence < 50%, automatically
        retries with FULL_HYBRID strategy for better results.

        Args:
            query: ProcessedQuery

        Returns:
            FusedEvidence ready for generation
        """
        logger.info(f"Agent executing for query: {query.original_question}")

        # Step 1: Decide strategy
        strategy = self.decide_strategy(query)
        cache_key = f"{query.normalized_question.lower()}::{strategy.value}"
        cached = self._retrieval_cache.get(cache_key)
        if cached is not None:
            cached_copy = cached.model_copy(deep=True)
            cached_copy.metadata["retrieval_cache_hit"] = True
            return cached_copy
        original_strategy = strategy

        # Step 2: Retrieve with chosen strategy
        evidences = self.retrieve_with_strategy(query, strategy)

        # Step 3: Pre-fusion confidence check and fuse evidence
        # Compute pre-fusion average confidence from initial evidences
        pre_fusion_confidence = 0.0
        if evidences:
            pre_fusion_confidence = sum(
                e.confidence for e in evidences) / len(evidences)
        logger.info(
            f"Pre-fusion confidence (initial strategy): {pre_fusion_confidence:.2f}")
        fused = self.fuse_evidence(evidences, query)

        # Step 4: Check confidence and apply fallback if needed
        if agent_config.ENABLE_HYBRID_FALLBACK:
            confidence_threshold = agent_config.FALLBACK_CONFIDENCE_THRESHOLD

            if fused.combined_confidence < confidence_threshold:
                logger.warning(
                    f"Low confidence detected: {fused.combined_confidence:.2f} < {confidence_threshold:.2f}. "
                    f"Original strategy: {original_strategy}"
                )

                fallback_strategy = self._fallback_strategy(strategy, query)
                if fallback_strategy is not None:
                    logger.info(
                        "Applying intelligent fallback: Retrying with FULL_HYBRID strategy")

                    # Retrieve with FULL_HYBRID and combine with initial evidences
                    hybrid_evidences = self.retrieve_with_strategy(query, fallback_strategy)
                    combined_evidences = self._deduplicate_evidences(
                        evidences + hybrid_evidences)
                    fused = self.fuse_evidence(combined_evidences, query)

                    logger.info(
                        f"Fallback complete. New confidence: {fused.combined_confidence:.2f} "
                        f"(improved: {fused.combined_confidence >= confidence_threshold})"
                    )

                    # Add metadata about fallback
                    if not hasattr(fused, 'metadata'):
                        fused.metadata = {}
                    fused.metadata['fallback_applied'] = True
                    fused.metadata['original_strategy'] = str(
                        original_strategy)
                    fused.metadata['fallback_strategy'] = fallback_strategy.value
                    fused.metadata['pre_fusion_confidence'] = round(
                        pre_fusion_confidence, 2)
                else:
                    logger.warning("No additional available retriever for fallback")
            else:
                logger.info(
                    f"Confidence acceptable: {fused.combined_confidence:.2f} >= {confidence_threshold:.2f}"
                )

        # Step 5: Entity-aware re-ranking
        # Boost evidence that actually mentions the query's key entities
        # This prevents semantically similar but irrelevant docs from dominating
        if query.entities and fused.evidences:
            fused.evidences = self._rerank_by_entity_relevance(
                fused.evidences, query
            )

        fused.metadata["support_score"] = round(
            self._calculate_support_score(fused.evidences, query), 4
        )
        fused.metadata["selected_strategy"] = strategy.value
        self._retrieval_cache.set(cache_key, fused.model_copy(deep=True))

        logger.info(
            f"Agent execution complete with {len(fused.evidences)} evidences")

        return fused

    def _rerank_by_entity_relevance(
        self,
        evidences: List[RetrievedEvidence],
        query: ProcessedQuery
    ) -> List[RetrievedEvidence]:
        """
        Re-rank evidences by how many query entities they mention.

        Boosts evidence that contains the actual queried entities,
        penalizing semantically similar but topically irrelevant results.

        Args:
            evidences: Fused evidence list
            query: Processed query with extracted entities

        Returns:
            Re-ranked evidence list
        """
        # Extract meaningful entity texts (skip generic ones like 'prevalence')
        generic_terms = {'prevalence', 'treatment', 'symptoms', 'diagnosis',
                         'causes', 'risk', 'factors', 'management', 'prognosis'}
        key_entities = [
            e.text.lower() for e in query.entities
            if e.text.lower() not in generic_terms and len(e.text) > 2
        ]

        if not key_entities:
            return evidences

        # First, evaluate matches for all evidences
        matches_per_ev = []
        max_matches = 0

        for ev in evidences:
            content_lower = ev.content.lower()
            focus_lower = ev.metadata.get('focus', '').lower()

            # Count how many key entities appear in this evidence
            entity_matches = sum(
                1 for entity in key_entities
                if entity in content_lower or entity in focus_lower
            )
            matches_per_ev.append((ev, entity_matches))
            if entity_matches > max_matches:
                max_matches = entity_matches

        # Apply boosts and penalties
        for ev, entity_matches in matches_per_ev:
            if entity_matches > 0:
                boost = 1.0 + (0.10 * entity_matches)
                ev.confidence = min(ev.confidence * boost, 1.0)
                logger.debug(
                    f"Entity boost: {entity_matches} matches, "
                    f"boosted to {ev.confidence:.3f} - {ev.metadata.get('focus', 'unknown')}"
                )
            elif max_matches > 0:
                # If we found relevant docs, severely penalize the completely irrelevant ones
                # so they don't pollute the context window
                ev.confidence *= 0.3
                logger.debug(
                    f"Entity penalty applied (0 matches) - "
                    f"reduced to {ev.confidence:.3f} - {ev.metadata.get('focus', 'unknown')}"
                )

        # Re-sort by boosted confidence
        evidences.sort(key=lambda x: x.confidence, reverse=True)
        logger.info(
            f"Entity re-ranking applied with {len(key_entities)} key entities: {key_entities}"
        )

        return evidences


# Singleton instance
_agent_instance = None


def get_agent_controller() -> AgentController:
    """Get or create AgentController singleton"""
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = AgentController()
    return _agent_instance
