"""
Knowledge Graph retrieval using Neo4j/NetworkX
"""
from typing import List, Dict, Any, Optional, Iterable, Tuple
from pathlib import Path
import pickle
import re
import networkx as nx
from loguru import logger

from backend.config import settings
from backend.models import RetrievedEvidence, ProcessedQuery, MedicalEntity
from backend.utils import normalize_medical_term


class KnowledgeGraphRetriever:
    """Handles retrieval from medical knowledge graph"""

    def __init__(self, use_neo4j: Optional[bool] = None):
        """
        Initialize KG retriever

        Args:
            use_neo4j: If True, use Neo4j; if False, use NetworkX; if None, read from settings.NEO4J_ENABLED
        """
        # Determine backend from argument or settings
        if use_neo4j is None:
            self.use_neo4j = getattr(settings, "neo4j_enabled", False)
        else:
            self.use_neo4j = use_neo4j
        self.graph_path = Path(getattr(settings, "kg_store_path", "./data/knowledge_graph.pkl"))
        self.neo4j_database = getattr(settings, "neo4j_database", "neo4j")
        self.graph = None
        self.neo4j_driver = None

        if self.use_neo4j:
            self._init_neo4j()
        else:
            self._init_networkx()

    def _init_neo4j(self):
        """Initialize cloud/managed Neo4j connection with pooling, schema constraints, and indexes"""
        try:
            from neo4j import GraphDatabase

            self.neo4j_driver = GraphDatabase.driver(
                settings.neo4j_uri,
                auth=(settings.neo4j_user, settings.neo4j_password),
                max_connection_pool_size=getattr(settings, "neo4j_max_connection_pool_size", 50),
                connection_timeout=getattr(settings, "neo4j_connection_timeout", 15.0),
                connection_acquisition_timeout=30.0,
                max_transaction_retry_time=30.0,
            )

            # Verify connectivity (supports AuraDB neo4j+s:// and local bolt://)
            if hasattr(self.neo4j_driver, "verify_connectivity"):
                self.neo4j_driver.verify_connectivity()
            with self.neo4j_driver.session(database=self.neo4j_database) as session:
                result = session.run("RETURN 1")
                result.single()

            self._ensure_neo4j_schema()
            logger.info(
                f"Neo4j connection established (database={self.neo4j_database})"
            )

        except Exception as e:
            if not getattr(settings, "neo4j_fallback_to_networkx", True):
                logger.error(f"Neo4j connection failed and fallback disabled: {e}")
                raise
            logger.warning(
                f"Failed to connect to Neo4j: {e}. Falling back to NetworkX"
            )
            self.use_neo4j = False
            self._init_networkx()

    def _ensure_neo4j_schema(self):
        """Create uniqueness constraints and indexes idempotently for production Neo4j queries."""
        if not self.neo4j_driver:
            return
        statements = [
            "CREATE CONSTRAINT entity_name_unique IF NOT EXISTS FOR (e:Entity) REQUIRE e.name IS UNIQUE",
            "CREATE INDEX entity_name_lower_idx IF NOT EXISTS FOR (e:Entity) ON (e.name_lower)",
            "CREATE FULLTEXT INDEX entity_fulltext_idx IF NOT EXISTS FOR (e:Entity) ON EACH [e.name, e.description]",
        ]
        with self.neo4j_driver.session(database=self.neo4j_database) as session:
            for stmt in statements:
                try:
                    session.run(stmt)
                except Exception as exc:
                    logger.debug(f"Schema statement skipped ({stmt[:45]}...): {exc}")

    def _init_networkx(self):
        """Initialize in-memory NetworkX graph (loading persisted KG if present)"""
        if self.graph_path.exists():
            try:
                with open(self.graph_path, "rb") as f:
                    loaded = pickle.load(f)
                if isinstance(loaded, nx.MultiDiGraph):
                    self.graph = loaded
                    logger.info(
                        f"Loaded persisted NetworkX knowledge graph from {self.graph_path} "
                        f"({len(self.graph.nodes)} nodes, {len(self.graph.edges)} edges)"
                    )
                    return
            except Exception as e:
                logger.warning(f"Failed to load persisted KG at {self.graph_path}: {e}")

        self.graph = nx.MultiDiGraph()
        logger.info("Initialized NetworkX knowledge graph")

        # Add sample medical knowledge (supplemented by build_knowledge_graph.py)
        self._add_sample_knowledge()

    def reset_graph(self, keep_sample: bool = True):
        """Reset the knowledge graph (supports both NetworkX and Neo4j)."""
        if self.use_neo4j and self.neo4j_driver:
            with self.neo4j_driver.session(database=self.neo4j_database) as session:
                session.run("MATCH (n:Entity) DETACH DELETE n")
            logger.info("Cleared existing :Entity nodes in Neo4j")
            return
        self.graph = nx.MultiDiGraph()
        if keep_sample:
            self._add_sample_knowledge()

    def save_graph(self, path: Optional[Path] = None) -> bool:
        """Persist NetworkX knowledge graph to disk."""
        if self.use_neo4j or self.graph is None:
            return False
        target = Path(path) if path else self.graph_path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as f:
                pickle.dump(self.graph, f)
            logger.info(
                f"Saved NetworkX knowledge graph to {target} "
                f"({len(self.graph.nodes)} nodes, {len(self.graph.edges)} edges)"
            )
            return True
        except Exception as e:
            logger.error(f"Error saving NetworkX knowledge graph: {e}")
            return False

    def get_stats(self) -> Dict[str, Any]:
        """Return node and edge statistics for the knowledge graph."""
        if self.use_neo4j and self.neo4j_driver:
            try:
                with self.neo4j_driver.session(database=self.neo4j_database) as session:
                    node_rec = session.run("MATCH (n:Entity) RETURN count(n) AS c").single()
                    edge_rec = session.run("MATCH (:Entity)-[r]->(:Entity) RETURN count(r) AS c").single()
                return {
                    "backend": "neo4j",
                    "database": self.neo4j_database,
                    "nodes": node_rec["c"] if node_rec else 0,
                    "edges": edge_rec["c"] if edge_rec else 0,
                }
            except Exception as e:
                return {"backend": "neo4j", "database": self.neo4j_database, "error": str(e)}
        if self.graph is not None:
            return {
                "backend": "networkx",
                "nodes": len(self.graph.nodes),
                "edges": len(self.graph.edges),
                "path": str(self.graph_path),
            }
        return {"backend": "none", "nodes": 0, "edges": 0}

    def _add_sample_knowledge(self):
        """Add comprehensive medical knowledge to NetworkX graph - Common conditions & facts"""

        # === DIABETES (Type 1 & Type 2) ===
        self.graph.add_node("Diabetes", type="Disease",
                            description="Metabolic disorder affecting blood sugar")
        self.graph.add_node("Type1Diabetes", type="Disease",
                            description="Autoimmune diabetes requiring insulin")
        self.graph.add_node("Type2Diabetes", type="Disease",
                            description="Type 2 Diabetes Mellitus")
        self.graph.add_node("GestationalDiabetes", type="Disease",
                            description="Diabetes during pregnancy")

        # Diabetes Symptoms
        self.graph.add_node("IncreasedThirst", type="Symptom",
                            description="Excessive thirst (polydipsia)")
        self.graph.add_node("FrequentUrination", type="Symptom",
                            description="Increased urination (polyuria)")
        self.graph.add_node("UnexplainedWeightLoss", type="Symptom",
                            description="Weight loss without trying")
        self.graph.add_node("BlurredVision", type="Symptom",
                            description="Vision problems")
        self.graph.add_node("Fatigue", type="Symptom",
                            description="Extreme tiredness")
        self.graph.add_node("SlowHealingSores", type="Symptom",
                            description="Wounds heal slowly")

        # Diabetes Treatments
        self.graph.add_node("Insulin", type="Drug",
                            description="Hormone regulating blood sugar")
        self.graph.add_node("Metformin", type="Drug",
                            description="Oral diabetes medication")

        # Diabetes Risk Factors
        self.graph.add_node("Obesity", type="RiskFactor",
                            description="Excess body weight")
        self.graph.add_node("FamilyHistory", type="RiskFactor",
                            description="Genetic predisposition")
        self.graph.add_node(
            "PhysicalInactivity", type="RiskFactor", description="Sedentary lifestyle")

        # Diabetes Complications
        self.graph.add_node("DiabeticRetinopathy", type="Complication",
                            description="Eye damage from diabetes")
        self.graph.add_node("DiabeticNeuropathy", type="Complication",
                            description="Nerve damage from diabetes")
        self.graph.add_node("KidneyDisease", type="Complication",
                            description="Diabetic nephropathy")

        # Diabetes Relationships
        self.graph.add_edge("Diabetes", "IncreasedThirst",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge("Diabetes", "FrequentUrination",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge("Diabetes", "BlurredVision",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Type1Diabetes", "IncreasedThirst", relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Type1Diabetes", "UnexplainedWeightLoss", relation="HAS_SYMPTOM")
        self.graph.add_edge("Type1Diabetes", "Fatigue", relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Type2Diabetes", "IncreasedThirst", relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Type2Diabetes", "FrequentUrination", relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Type2Diabetes", "SlowHealingSores", relation="HAS_SYMPTOM")

        self.graph.add_edge("Type1Diabetes", "Insulin", relation="TREATED_BY")
        self.graph.add_edge("Type2Diabetes", "Metformin",
                            relation="TREATED_BY")
        self.graph.add_edge("Metformin", "Type2Diabetes", relation="TREATS")
        self.graph.add_edge("Insulin", "Type1Diabetes", relation="TREATS")

        self.graph.add_edge("Type2Diabetes", "Obesity", relation="RISK_FACTOR")
        self.graph.add_edge(
            "Type2Diabetes", "PhysicalInactivity", relation="RISK_FACTOR")
        self.graph.add_edge("Diabetes", "FamilyHistory",
                            relation="RISK_FACTOR")

        self.graph.add_edge("Diabetes", "DiabeticRetinopathy",
                            relation="COMPLICATION")
        self.graph.add_edge("Diabetes", "DiabeticNeuropathy",
                            relation="COMPLICATION")
        self.graph.add_edge("Diabetes", "KidneyDisease",
                            relation="COMPLICATION")

        # === HYPERTENSION (High Blood Pressure) ===
        self.graph.add_node("Hypertension", type="Disease",
                            description="High blood pressure")
        self.graph.add_node("HighBloodPressure", type="Disease",
                            description="Elevated blood pressure")

        # Hypertension Symptoms
        self.graph.add_node("Headache", type="Symptom",
                            description="Pain in head")
        self.graph.add_node("Dizziness", type="Symptom",
                            description="Feeling lightheaded")
        self.graph.add_node("Nosebleeds", type="Symptom",
                            description="Bleeding from nose")
        self.graph.add_node("ShortnessOfBreath", type="Symptom",
                            description="Difficulty breathing")

        # Hypertension Treatments
        self.graph.add_node("Lisinopril", type="Drug",
                            description="ACE inhibitor for hypertension")
        self.graph.add_node("Amlodipine", type="Drug",
                            description="Calcium channel blocker")

        # Hypertension Relationships
        self.graph.add_edge("Hypertension", "Headache", relation="HAS_SYMPTOM")
        self.graph.add_edge("Hypertension", "Dizziness",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "Hypertension", "ShortnessOfBreath", relation="HAS_SYMPTOM")
        self.graph.add_edge("Hypertension", "Lisinopril",
                            relation="TREATED_BY")
        self.graph.add_edge("Hypertension", "Amlodipine",
                            relation="TREATED_BY")
        self.graph.add_edge("Obesity", "Hypertension", relation="CAUSES")

        # === ASTHMA ===
        self.graph.add_node("Asthma", type="Disease",
                            description="Chronic lung condition")
        self.graph.add_node("Wheezing", type="Symptom",
                            description="Whistling sound when breathing")
        self.graph.add_node("ChestTightness", type="Symptom",
                            description="Tight feeling in chest")
        self.graph.add_node("Coughing", type="Symptom",
                            description="Persistent cough")
        self.graph.add_node("Albuterol", type="Drug",
                            description="Bronchodilator inhaler")

        self.graph.add_edge("Asthma", "Wheezing", relation="HAS_SYMPTOM")
        self.graph.add_edge("Asthma", "ShortnessOfBreath",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge("Asthma", "ChestTightness", relation="HAS_SYMPTOM")
        self.graph.add_edge("Asthma", "Coughing", relation="HAS_SYMPTOM")
        self.graph.add_edge("Asthma", "Albuterol", relation="TREATED_BY")

        # === INFLUENZA (Flu) ===
        self.graph.add_node("Influenza", type="Disease",
                            description="Viral respiratory infection")
        self.graph.add_node("Flu", type="Disease",
                            description="Influenza virus infection")
        self.graph.add_node("Fever", type="Symptom",
                            description="Elevated body temperature")
        self.graph.add_node("BodyAches", type="Symptom",
                            description="Muscle pain")
        self.graph.add_node("Chills", type="Symptom",
                            description="Feeling cold")
        self.graph.add_node("SoreThroat", type="Symptom",
                            description="Throat pain")

        self.graph.add_edge("Influenza", "Fever", relation="HAS_SYMPTOM")
        self.graph.add_edge("Influenza", "BodyAches", relation="HAS_SYMPTOM")
        self.graph.add_edge("Influenza", "Chills", relation="HAS_SYMPTOM")
        self.graph.add_edge("Influenza", "Coughing", relation="HAS_SYMPTOM")
        self.graph.add_edge("Influenza", "SoreThroat", relation="HAS_SYMPTOM")
        self.graph.add_edge("Influenza", "Fatigue", relation="HAS_SYMPTOM")

        # === DEPRESSION ===
        self.graph.add_node("Depression", type="Disease",
                            description="Mental health disorder")
        self.graph.add_node("Sadness", type="Symptom",
                            description="Persistent low mood")
        self.graph.add_node("LossOfInterest", type="Symptom",
                            description="Anhedonia")
        self.graph.add_node("SleepProblems", type="Symptom",
                            description="Insomnia or hypersomnia")
        self.graph.add_node("Sertraline", type="Drug",
                            description="SSRI antidepressant")

        self.graph.add_edge("Depression", "Sadness", relation="HAS_SYMPTOM")
        self.graph.add_edge("Depression", "LossOfInterest",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge("Depression", "Fatigue", relation="HAS_SYMPTOM")
        self.graph.add_edge("Depression", "SleepProblems",
                            relation="HAS_SYMPTOM")
        self.graph.add_edge("Depression", "Sertraline", relation="TREATED_BY")

        # === HEART DISEASE ===
        self.graph.add_node("CoronaryArteryDisease", type="Disease",
                            description="Narrowing of heart arteries")
        self.graph.add_node("HeartAttack", type="Disease",
                            description="Myocardial infarction")
        self.graph.add_node("ChestPain", type="Symptom",
                            description="Angina or heart pain")
        self.graph.add_node("Aspirin", type="Drug",
                            description="Blood thinner")

        self.graph.add_edge("CoronaryArteryDisease",
                            "ChestPain", relation="HAS_SYMPTOM")
        self.graph.add_edge("HeartAttack", "ChestPain", relation="HAS_SYMPTOM")
        self.graph.add_edge(
            "HeartAttack", "ShortnessOfBreath", relation="HAS_SYMPTOM")
        self.graph.add_edge("CoronaryArteryDisease",
                            "Aspirin", relation="TREATED_BY")

        # === COMMON INFECTIONS ===
        self.graph.add_node("Sinusitis", type="Disease",
                            description="Sinus infection")
        self.graph.add_node("Amoxicillin", type="Drug",
                            description="Antibiotic")
        self.graph.add_node("Doxycycline", type="Drug",
                            description="Antibiotic")
        self.graph.add_node("Nausea", type="Symptom",
                            description="Feeling of sickness")
        self.graph.add_node("Diarrhea", type="Symptom",
                            description="Loose stools")

        self.graph.add_edge("Sinusitis", "Headache", relation="HAS_SYMPTOM")
        self.graph.add_edge("Sinusitis", "Amoxicillin", relation="TREATED_BY")
        self.graph.add_edge("Sinusitis", "Doxycycline", relation="TREATED_BY")
        self.graph.add_edge("Metformin", "Nausea", relation="CAUSES")
        self.graph.add_edge("Metformin", "Diarrhea", relation="CAUSES")

        logger.info(
            f"Added comprehensive knowledge: {len(self.graph.nodes)} nodes, {len(self.graph.edges)} edges")

    def add_knowledge(
        self,
        subject: str,
        predicate: str,
        obj: str,
        metadata: Optional[Dict[str, Any]] = None
    ):
        """
        Add a triple to the knowledge graph

        Args:
            subject: Subject node
            predicate: Relationship type
            obj: Object node
            metadata: Additional metadata
        """
        if self.use_neo4j:
            self._add_to_neo4j(subject, predicate, obj, metadata)
        else:
            self._add_to_networkx(subject, predicate, obj, metadata)

    def _add_to_networkx(
        self,
        subject: str,
        predicate: str,
        obj: str,
        metadata: Optional[Dict[str, Any]] = None
    ):
        """Add deduplicated triple with provenance metadata to NetworkX graph"""
        if not subject or not obj:
            return
        meta = dict(metadata or {})
        self.graph.add_node(subject)
        self.graph.add_node(obj)

        # Avoid duplicate (subject, predicate, object) edges
        existing = self.graph.get_edge_data(subject, obj)
        if existing:
            for key, edge_data in existing.items():
                if edge_data.get("relation") == predicate:
                    # Enrich citation if missing
                    if meta.get("citation") and not edge_data.get("citation"):
                        edge_data.update(meta)
                    return

        self.graph.add_edge(
            subject, obj, relation=predicate, **meta)

    @staticmethod
    def _sanitize_predicate(predicate: str) -> str:
        safe = re.sub(r"[^A-Z0-9_]", "_", str(predicate).upper()).strip("_") or "RELATED_TO"
        if safe[0].isdigit():
            safe = f"REL_{safe}"
        return safe

    def _add_to_neo4j(
        self,
        subject: str,
        predicate: str,
        obj: str,
        metadata: Optional[Dict[str, Any]] = None
    ):
        """Add a single triple to Neo4j with sanitized relationship type and lowercase index key"""
        if not self.neo4j_driver or not subject or not obj:
            return

        safe_predicate = self._sanitize_predicate(predicate)

        with self.neo4j_driver.session(database=self.neo4j_database) as session:
            query = f"""
            MERGE (s:Entity {{name: $subject}})
            SET s.name_lower = toLower($subject)
            MERGE (o:Entity {{name: $object}})
            SET o.name_lower = toLower($object)
            MERGE (s)-[r:{safe_predicate}]->(o)
            SET r += $metadata, r.updated_at = timestamp()
            """
            session.run(
                query,
                subject=subject,
                object=obj,
                metadata=metadata or {},
            )

    def add_knowledge_batch(
        self,
        triples: Iterable[Tuple[Any, ...]],
        batch_size: Optional[int] = None,
    ) -> int:
        """
        Batch-ingest triples into Neo4j (via UNWIND transactions) or NetworkX.

        Each item can be (subject, predicate, obj) or (subject, predicate, obj, metadata).
        Returns the number of triples processed.
        """
        count = 0
        if not self.use_neo4j:
            for item in triples:
                subj, pred, obj = item[0], item[1], item[2]
                meta = item[3] if len(item) > 3 else None
                self._add_to_networkx(subj, pred, obj, meta)
                count += 1
            return count

        if not self.neo4j_driver:
            logger.error("Neo4j driver not initialized; cannot run batch ingest")
            return 0

        chunk_size = batch_size or getattr(settings, "neo4j_batch_size", 500)
        grouped: Dict[str, List[Dict[str, Any]]] = {}

        for item in triples:
            subj = str(item[0] or "").strip()
            pred = str(item[1] or "RELATED_TO").strip()
            obj = str(item[2] or "").strip()
            meta = dict(item[3]) if len(item) > 3 and item[3] else {}
            if not subj or not obj:
                continue
            safe_pred = self._sanitize_predicate(pred)
            grouped.setdefault(safe_pred, []).append(
                {"subject": subj, "object": obj, "metadata": meta}
            )
            count += 1

        def _write_batch(tx, cypher_query: str, rows: List[Dict[str, Any]]):
            tx.run(cypher_query, rows=rows)

        with self.neo4j_driver.session(database=self.neo4j_database) as session:
            for safe_pred, rows in grouped.items():
                query = f"""
                UNWIND $rows AS row
                MERGE (s:Entity {{name: row.subject}})
                SET s.name_lower = toLower(row.subject)
                MERGE (o:Entity {{name: row.object}})
                SET o.name_lower = toLower(row.object)
                MERGE (s)-[r:{safe_pred}]->(o)
                SET r += row.metadata, r.updated_at = timestamp()
                """
                for start in range(0, len(rows), chunk_size):
                    batch = rows[start : start + chunk_size]
                    if hasattr(session, "execute_write"):
                        session.execute_write(_write_batch, query, batch)
                    else:
                        session.run(query, rows=batch)

        logger.info(f"Batch-ingested {count} triples into Neo4j ({len(grouped)} relation types)")
        return count

    def query_networkx(self, entities: List[MedicalEntity], top_k: int) -> List[RetrievedEvidence]:
        """Query NetworkX graph for entities with provenance citations"""
        evidences: List[RetrievedEvidence] = []
        seen_triples = set()

        for entity in entities:
            entity_text = normalize_medical_term(entity.text)
            if not entity_text:
                continue

            # Match nodes cleanly: exact first, then whole-word/substring for terms >= 3 chars
            scored_nodes = []
            for node in self.graph.nodes():
                node_norm = normalize_medical_term(str(node))
                if not node_norm:
                    continue
                if node_norm == entity_text:
                    scored_nodes.append((node, 0.95))
                elif len(entity_text) >= 3 and (
                    entity_text in node_norm or node_norm in entity_text
                ):
                    scored_nodes.append((node, 0.85))

            for node, base_conf in scored_nodes:
                out_edges = self.graph.out_edges(node, data=True)
                in_edges = self.graph.in_edges(node, data=True)

                for direction, edge_iter in (("out", out_edges), ("in", in_edges)):
                    for source, target, data in edge_iter:
                        relation = data.get("relation", "RELATED_TO")
                        triple_key = (str(source), str(relation), str(target))
                        if triple_key in seen_triples:
                            continue
                        seen_triples.add(triple_key)

                        other_node = target if direction == "out" else source
                        other_desc = self.graph.nodes.get(other_node, {}).get("description", "")
                        citation = data.get("citation") or data.get("source") or "Medical Knowledge Graph"

                        content = f"{source} {relation} {target}."
                        if other_desc:
                            content += f" {other_desc}"
                        content += f" [Source: {citation}]"

                        evidence = RetrievedEvidence(
                            source_type="kg",
                            content=content,
                            confidence=base_conf,
                            metadata={
                                "subject": source,
                                "predicate": relation,
                                "object": target,
                                "entity_type": entity.entity_type,
                                "source": data.get("source", "kg"),
                                "citation": citation,
                                "url": data.get("url", ""),
                            }
                        )
                        evidences.append(evidence)

        # Sort by confidence and return top k
        evidences.sort(key=lambda x: x.confidence, reverse=True)
        return evidences[:top_k]

    def query_neo4j(self, entities: List[MedicalEntity], top_k: int) -> List[RetrievedEvidence]:
        """Query Neo4j graph with case-insensitive indexed lookup and citation provenance"""
        if not self.neo4j_driver:
            return []

        evidences: List[RetrievedEvidence] = []
        seen_triples = set()

        with self.neo4j_driver.session(database=self.neo4j_database) as session:
            for entity in entities:
                term = (entity.text or "").strip()
                term_lower = normalize_medical_term(term)
                if not term_lower:
                    continue

                if len(term_lower) >= 3:
                    query = """
                    MATCH (s:Entity)-[r]->(o:Entity)
                    WHERE coalesce(s.name_lower, toLower(s.name)) = $term_lower
                       OR coalesce(o.name_lower, toLower(o.name)) = $term_lower
                       OR coalesce(s.name_lower, toLower(s.name)) CONTAINS $term_lower
                       OR coalesce(o.name_lower, toLower(o.name)) CONTAINS $term_lower
                    WITH s, r, o,
                         CASE WHEN coalesce(s.name_lower, toLower(s.name)) = $term_lower
                                OR coalesce(o.name_lower, toLower(o.name)) = $term_lower
                              THEN 0.95 ELSE 0.85 END AS conf
                    RETURN s.name AS subject,
                           type(r) AS predicate,
                           o.name AS object,
                           r.citation AS citation,
                           r.source AS source,
                           r.url AS url,
                           s.description AS subj_desc,
                           o.description AS obj_desc,
                           conf AS confidence
                    ORDER BY conf DESC
                    LIMIT $top_k
                    """
                else:
                    query = """
                    MATCH (s:Entity)-[r]->(o:Entity)
                    WHERE coalesce(s.name_lower, toLower(s.name)) = $term_lower
                       OR coalesce(o.name_lower, toLower(o.name)) = $term_lower
                    RETURN s.name AS subject,
                           type(r) AS predicate,
                           o.name AS object,
                           r.citation AS citation,
                           r.source AS source,
                           r.url AS url,
                           s.description AS subj_desc,
                           o.description AS obj_desc,
                           0.95 AS confidence
                    LIMIT $top_k
                    """

                results = session.run(
                    query, term_lower=term_lower, top_k=top_k
                )

                for record in results:
                    subj = record["subject"]
                    pred = record["predicate"]
                    obj = record["object"]
                    triple_key = (subj, pred, obj)
                    if triple_key in seen_triples:
                        continue
                    seen_triples.add(triple_key)

                    citation = record.get("citation") or record.get("source") or "Neo4j Knowledge Graph"
                    desc = record.get("obj_desc") or record.get("subj_desc") or ""
                    content = f"{subj} {pred} {obj}."
                    if desc:
                        content += f" {desc}"
                    content += f" [Source: {citation}]"

                    evidence = RetrievedEvidence(
                        source_type="kg",
                        content=content,
                        confidence=float(record.get("confidence") or 0.9),
                        metadata={
                            "subject": subj,
                            "predicate": pred,
                            "object": obj,
                            "entity_type": entity.entity_type,
                            "source": record.get("source") or "neo4j",
                            "citation": citation,
                            "url": record.get("url") or "",
                        },
                    )
                    evidences.append(evidence)

        evidences.sort(key=lambda x: x.confidence, reverse=True)
        return evidences[:top_k]

    def retrieve(self, query: ProcessedQuery, top_k: int = None) -> List[RetrievedEvidence]:
        """
        Retrieve relevant knowledge from graph

        Args:
            query: ProcessedQuery with extracted entities
            top_k: Number of results to return

        Returns:
            List of RetrievedEvidence
        """
        top_k = top_k or settings.top_k_kg

        if not query.entities:
            logger.info("No entities found for KG retrieval")
            return []

        logger.info(f"Retrieving from KG for {len(query.entities)} entities")

        if self.use_neo4j:
            evidences = self.query_neo4j(query.entities, top_k)
        else:
            evidences = self.query_networkx(query.entities, top_k)

        logger.info(f"Retrieved {len(evidences)} facts from knowledge graph")
        return evidences

    def close(self):
        """Close connections"""
        if self.neo4j_driver:
            self.neo4j_driver.close()
            logger.info("Closed Neo4j connection")


# Singleton instance
_kg_retriever_instance = None


def get_kg_retriever() -> KnowledgeGraphRetriever:
    """Get or create KG retriever singleton"""
    global _kg_retriever_instance
    if _kg_retriever_instance is None:
        _kg_retriever_instance = KnowledgeGraphRetriever()
    return _kg_retriever_instance
