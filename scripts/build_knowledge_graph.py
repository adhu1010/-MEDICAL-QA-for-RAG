"""
Build and persist the Medical Knowledge Graph with provenance citations.

Ingests structured knowledge triples from:
  1. Disease Ontology (data/disease_ontology_processed.json)
  2. UMLS exports (data/umls/*.json or data/enterprise/umls/*.json)
  3. MedQuAD QA focus/category/relation facts (with NIH/Mayo/CDC citations)
  4. PubMed abstracts (MeSH & biomedical relation extraction with PMID citations)
  5. Custom triple files (data/custom/*kg_triples*.json / .jsonl)
  6. Core curated sample UMLS triples (fallback/baseline)

Persists the resulting NetworkX graph to settings.kg_store_path (or writes to
Neo4j when NEO4J_ENABLED=True).
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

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
from backend.preprocessing.document_processor import (
    format_medquad_citation,
    format_pubmed_citation,
    sanitize_metadata,
)
from backend.retrievers import get_kg_retriever

TripleWithMeta = Tuple[str, str, str, Dict[str, Any]]


def _resolve_path(path: Path) -> Path:
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def load_disease_ontology_triples(max_diseases: Optional[int] = None) -> List[TripleWithMeta]:
    """Load Disease Ontology triples with resolved parent names and DOID citations."""
    data_dir = _resolve_path(settings.data_dir)
    do_file = data_dir / "disease_ontology_processed.json"
    if not do_file.exists():
        logger.info(f"Disease Ontology file not found at {do_file} (skipping)")
        return []

    logger.info(f"Loading Disease Ontology from {do_file}")
    diseases = json.loads(do_file.read_text(encoding="utf-8"))
    if max_diseases is not None:
        diseases = diseases[:max_diseases]

    # Build lookup in case the JSON only has raw DOID parent IDs
    id_to_name = {d.get("id"): d.get("name") for d in diseases if d.get("id") and d.get("name")}
    triples: List[TripleWithMeta] = []

    for disease in diseases:
        name = (disease.get("name") or "").strip()
        doid = (disease.get("id") or "").strip()
        if not name:
            continue

        url = f"https://disease-ontology.org/?id={doid}" if doid else "https://disease-ontology.org/"
        citation = f"Disease Ontology ({doid})" if doid else "Disease Ontology"
        meta = sanitize_metadata({"source": "disease_ontology", "doid": doid, "url": url, "citation": citation})

        if disease.get("definition"):
            definition = str(disease["definition"]).strip()[:240]
            triples.append((name, "DEFINITION", definition, meta))

        for rel in disease.get("relationships", []):
            if rel.get("type") == "is_a":
                target_id = rel.get("target_id") or rel.get("target") or ""
                target_name = rel.get("target_name") or id_to_name.get(target_id, target_id)
                if target_name:
                    triples.append((name, "IS_A", str(target_name).strip(), meta))

        for synonym in disease.get("synonyms", [])[:5]:
            if synonym:
                triples.append((name, "SYNONYM", str(synonym).strip(), meta))

    logger.info(f"Extracted {len(triples)} cited triples from Disease Ontology")
    return triples


def load_umls_triples() -> List[TripleWithMeta]:
    """Load UMLS triples exported by scripts/download_umls.py."""
    data_dir = _resolve_path(settings.data_dir)
    search_dirs = [_resolve_path(settings.umls_path), data_dir / "enterprise" / "umls"]

    triples: List[TripleWithMeta] = []
    for folder in search_dirs:
        if not folder.exists():
            continue
        for json_file in sorted(folder.glob("*.json")):
            try:
                items = json.loads(json_file.read_text(encoding="utf-8"))
                if not isinstance(items, list):
                    continue
                for item in items:
                    subj = str(item.get("subject") or "").strip()
                    pred = str(item.get("predicate") or "RELATED_TO").strip()
                    obj = str(item.get("object") or "").strip()
                    if not subj or not obj:
                        continue
                    cui = str(item.get("cui") or "").strip()
                    citation = str(item.get("citation") or (f"UMLS ({cui})" if cui else "UMLS Metathesaurus"))
                    meta = sanitize_metadata(
                        {
                            "source": "umls",
                            "citation": citation,
                            "url": "https://uts.nlm.nih.gov/uts/umls/home",
                        }
                    )
                    triples.append((subj, pred, obj, meta))
            except Exception as exc:
                logger.warning(f"Failed reading UMLS file {json_file}: {exc}")

    if triples:
        logger.info(f"Extracted {len(triples)} cited triples from UMLS")
    return triples


def load_medquad_triples() -> List[TripleWithMeta]:
    """Extract entity/category/clinical facts from MedQuAD with full citations."""
    data_dir = _resolve_path(settings.data_dir)
    medquad_dir = _resolve_path(settings.medquad_path)
    processed_file = data_dir / "medquad_processed.json"
    sample_file = medquad_dir / "sample_qa_pairs.json"
    target_file = processed_file if processed_file.exists() else sample_file

    if not target_file.exists():
        return []

    items = json.loads(target_file.read_text(encoding="utf-8"))
    triples: List[TripleWithMeta] = []

    type_to_predicate = {
        "symptoms": "HAS_SYMPTOM_INFO",
        "side effects": "HAS_SIDE_EFFECT_INFO",
        "treatment": "TREATMENT_INFO",
        "definition": "DEFINITION",
        "mechanism": "MECHANISM_INFO",
    }

    for item in items:
        focus = (item.get("focus") or "").strip()
        category = (item.get("category") or "").strip()
        question = (item.get("question") or "").strip()
        answer = (item.get("answer") or "").strip()
        qa_type = (item.get("type") or "").strip().lower()
        source_org = (item.get("source") or "MedQuAD").strip()
        url = (item.get("url") or "").strip()

        if not focus or not answer:
            continue

        citation = format_medquad_citation(
            source_org=source_org,
            category=category,
            question=question,
            url=url,
            source_file=str(item.get("source_file") or ""),
        )
        meta = sanitize_metadata(
            {
                "source": "medquad",
                "source_org": source_org,
                "url": url,
                "citation": citation,
            }
        )

        if category and category.lower() != focus.lower():
            triples.append((focus, "IN_CATEGORY", category, meta))

        pred = type_to_predicate.get(qa_type)
        if pred:
            # First sentence keeps KG nodes concise while preserving clinical fact + citation
            summary = answer.split(".")[0].strip()[:220]
            if summary:
                triples.append((focus, pred, summary, meta))

    logger.info(f"Extracted {len(triples)} cited triples from MedQuAD")
    return triples


# Lightweight biomedical relation patterns for PubMed abstracts
_RELATION_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b([A-Z][A-Za-z0-9\- ]{2,40})\s+(?:is|are)\s+(?:a|an|the)?\s*"
            r"(?:first-line\s+)?(?:medication|treatment|therapy|drug)\s+for\s+"
            r"([A-Za-z0-9\- ]{3,45}?)(?:[.,;]|$)"
        ),
        "TREATS",
    ),
    (
        re.compile(
            r"\b([A-Z][A-Za-z0-9\- ]{2,40})\s+(?:causes|induces|can cause)\s+"
            r"([A-Za-z0-9\- ]{3,45}?)(?:[.,;]|$)"
        ),
        "CAUSES",
    ),
    (
        re.compile(
            r"\b([A-Z][A-Za-z0-9\- ]{2,40})\s+(?:is|are)\s+characterized\s+by\s+"
            r"([A-Za-z0-9\- ]{3,45}?)(?:[.,;]|$)"
        ),
        "CHARACTERIZED_BY",
    ),
]


def load_pubmed_triples() -> List[TripleWithMeta]:
    """Extract MeSH keyword links & relation triples from PubMed abstracts with PMID citations."""
    data_dir = _resolve_path(settings.data_dir)
    pubmed_dir = _resolve_path(settings.pubmed_path)
    enterprise_pubmed_dir = data_dir / "enterprise" / "pubmed"

    json_files: List[Path] = []
    for folder in (pubmed_dir, enterprise_pubmed_dir):
        if folder.exists():
            json_files.extend(sorted(folder.glob("*.json")))

    if not json_files:
        return []

    triples: List[TripleWithMeta] = []
    for file_path in json_files:
        try:
            articles = json.loads(file_path.read_text(encoding="utf-8"))
            if not isinstance(articles, list):
                articles = [articles]
        except Exception as exc:
            logger.warning(f"Failed reading {file_path}: {exc}")
            continue

        for art in articles:
            pmid = str(art.get("pmid") or "").strip()
            title = str(art.get("title") or "").strip()
            abstract = str(art.get("abstract") or "").strip()
            authors = art.get("authors", "")
            if isinstance(authors, list):
                authors = ", ".join(str(a) for a in authors)
            journal = str(art.get("journal") or "").strip()
            year = art.get("year", "")
            doi = str(art.get("doi") or "").strip()
            url = str(art.get("url") or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")).strip()

            citation = format_pubmed_citation(
                pmid=pmid,
                title=title,
                authors=str(authors),
                journal=journal,
                year=year,
                doi=doi,
                url=url,
            )
            meta = sanitize_metadata(
                {
                    "source": "pubmed",
                    "pmid": pmid,
                    "doi": doi,
                    "url": url,
                    "citation": citation,
                }
            )

            # Extract pattern-based clinical relations from abstract sentences
            for pattern, predicate in _RELATION_PATTERNS:
                for match in pattern.finditer(abstract):
                    subj = match.group(1).strip()
                    obj = match.group(2).strip()
                    if 3 <= len(subj) <= 50 and 3 <= len(obj) <= 50:
                        triples.append((subj, predicate, obj, meta))

            # Connect primary topic/first keyword to co-occurring MeSH keywords
            keywords = [str(k).strip() for k in art.get("keywords", []) if str(k).strip()]
            anchor = str(art.get("topic") or (keywords[0] if keywords else "")).strip()
            if anchor and len(keywords) > 1:
                for kw in keywords[:5]:
                    if kw.lower() != anchor.lower():
                        triples.append((anchor, "ASSOCIATED_MESH_TERM", kw, meta))

    logger.info(f"Extracted {len(triples)} cited triples from PubMed")
    return triples


def load_custom_triples() -> List[TripleWithMeta]:
    """Load user-supplied KG triples from data/custom/*kg_triples*.json or .jsonl."""
    custom_dir = _resolve_path(settings.custom_docs_path)
    if not custom_dir.exists():
        return []

    triples: List[TripleWithMeta] = []
    for path in sorted(custom_dir.rglob("*kg_triples*.json*")):
        try:
            if path.suffix.lower() == ".jsonl":
                items = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            else:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                items = loaded if isinstance(loaded, list) else [loaded]

            for item in items:
                subj = str(item.get("subject") or "").strip()
                pred = str(item.get("predicate") or "RELATED_TO").strip()
                obj = str(item.get("object") or "").strip()
                if not subj or not obj:
                    continue
                meta = sanitize_metadata(
                    {
                        "source": item.get("source", "custom"),
                        "citation": item.get("citation", path.name),
                        "url": item.get("url", ""),
                    }
                )
                triples.append((subj, pred, obj, meta))
        except Exception as exc:
            logger.warning(f"Failed loading custom triples from {path}: {exc}")

    if triples:
        logger.info(f"Loaded {len(triples)} custom KG triples")
    return triples


def load_sample_umls_concepts() -> List[TripleWithMeta]:
    """Curated core medical knowledge triples with provenance."""
    meta = {
        "source": "curated_umls_sample",
        "citation": "Curated Clinical Reference (UMLS/NIH Baseline)",
        "url": "https://www.nlm.nih.gov/research/umls/",
    }
    raw = [
        ("Metformin", "TREATS", "Type2Diabetes"),
        ("Metformin", "CAUSES", "Nausea"),
        ("Metformin", "CAUSES", "Diarrhea"),
        ("Metformin", "CAUSES", "StomachUpset"),
        ("Metformin", "MECHANISM", "DecreasesGlucoseProduction"),
        ("Metformin", "MECHANISM", "ImprovesInsulinSensitivity"),
        ("Amoxicillin", "TREATS", "BacterialSinusitis"),
        ("Amoxicillin", "DRUG_CLASS", "Penicillin"),
        ("Amoxicillin", "CAUSES", "AllergicReaction"),
        ("Doxycycline", "TREATS", "BacterialSinusitis"),
        ("Doxycycline", "DRUG_CLASS", "Tetracycline"),
        ("Doxycycline", "ALTERNATIVE_FOR", "Amoxicillin"),
        ("Type2Diabetes", "CHARACTERIZED_BY", "Hyperglycemia"),
        ("Type2Diabetes", "CHARACTERIZED_BY", "InsulinResistance"),
        ("Type2Diabetes", "RISK_FACTOR", "Obesity"),
        ("Type2Diabetes", "RISK_FACTOR", "SedentaryLifestyle"),
        ("Type2Diabetes", "TREATED_BY", "Metformin"),
        ("BacterialSinusitis", "HAS_SYMPTOM", "FacialPain"),
        ("BacterialSinusitis", "HAS_SYMPTOM", "NasalCongestion"),
        ("BacterialSinusitis", "HAS_SYMPTOM", "Headache"),
        ("BacterialSinusitis", "TREATED_BY", "Amoxicillin"),
        ("BacterialSinusitis", "TREATED_BY", "Doxycycline"),
        ("Diabetes", "SUBTYPE", "Type1Diabetes"),
        ("Diabetes", "SUBTYPE", "Type2Diabetes"),
    ]
    return [(s, p, o, dict(meta)) for s, p, o in raw]


def build_knowledge_graph(
    reset: bool = False,
    max_diseases: Optional[int] = None,
) -> bool:
    """Build and persist the knowledge graph from all available medical sources."""
    logger.info("Building Knowledge Graph with provenance citations")

    kg_retriever = get_kg_retriever()
    if reset:
        kg_retriever.reset_graph(keep_sample=True)

    triples: List[TripleWithMeta] = []
    triples.extend(load_sample_umls_concepts())
    triples.extend(load_disease_ontology_triples(max_diseases=max_diseases))
    triples.extend(load_umls_triples())
    triples.extend(load_medquad_triples())
    triples.extend(load_pubmed_triples())
    triples.extend(load_custom_triples())

    kg_retriever.add_knowledge_batch(triples)

    if not kg_retriever.use_neo4j:
        kg_retriever.save_graph(_resolve_path(settings.kg_store_path))

    stats = kg_retriever.get_stats()
    logger.info(f"✓ Knowledge graph build complete: {stats}")
    return True


def main():
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Build and persist the Medical Knowledge Graph with citations."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset existing Knowledge Graph (Neo4j or NetworkX) before building",
    )
    parser.add_argument(
        "--max-diseases",
        type=int,
        default=None,
        help="Optional cap on Disease Ontology entries to ingest (default: all)",
    )
    args = parser.parse_args()

    success = build_knowledge_graph(reset=args.reset, max_diseases=args.max_diseases)
    if not success:
        logger.error("✗ Knowledge graph build failed")


if __name__ == "__main__":
    main()
