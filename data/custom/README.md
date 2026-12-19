# Custom Medical Documents & Knowledge Graph Triples

Place additional medical literature here to include it in ChromaDB, BM25, and the Knowledge Graph.

## Supported Formats for Vector & Sparse Retrieval

1. **JSON / JSONL** (e.g., `clinical_guidelines.json` or `.jsonl`)
   ```json
   [
     {
       "title": "ADA Standards of Care in Diabetes",
       "text": "Metformin should be continued as long as it is tolerated and not contraindicated...",
       "authors": "American Diabetes Association",
       "source_org": "ADA",
       "year": 2024,
       "url": "https://diabetesjournals.org/care",
       "category": "Diabetes"
     }
   ]
   ```

2. **Markdown / Text / PDF** (`*.md`, `*.txt`, `*.pdf`)
   - Add an optional sidecar `<filename>.meta.json` (for example `who_hypertension.pdf.meta.json`) to supply structured citation metadata:
   ```json
   {
     "title": "Guideline for the pharmacological treatment of hypertension in adults",
     "source_org": "World Health Organization",
     "year": 2021,
     "url": "https://www.who.int/publications/i/item/9789240033986",
     "category": "Hypertension"
   }
   ```
   *(PDF ingestion requires `pip install pypdf`.)*

## Custom Knowledge Graph Triples

Files matching `*kg_triples*.json` or `*kg_triples*.jsonl` are automatically ingested by `scripts/build_knowledge_graph.py`:
```json
[
  {
    "subject": "Metformin",
    "predicate": "CONTRAINDICATED_IN",
    "object": "SevereRenalImpairment",
    "citation": "FDA Metformin Prescribing Information (2024)",
    "url": "https://www.accessdata.fda.gov/"
  }
]
```

## Rebuild Commands

```bash
python scripts/build_vector_store.py --reset
python scripts/build_knowledge_graph.py --reset
```
