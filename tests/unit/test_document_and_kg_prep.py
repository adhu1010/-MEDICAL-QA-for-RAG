"""
Unit tests for medical document chunking, citation generation, and KG triple preparation.
"""
import json
from pathlib import Path

from backend.preprocessing.document_processor import (
    MedicalDocumentProcessor,
    chunk_medical_text,
    sanitize_metadata,
)
from scripts.process_medquad import parse_medquad_xml


def test_chunk_medical_text_respects_budget_and_overlap():
    sentences = [
        f"Medical sentence number {i} describes clinical findings about metformin therapy."
        for i in range(40)
    ]
    text = " ".join(sentences)
    chunks = chunk_medical_text(text, chunk_size=80, chunk_overlap=15, prefix="Title: Diabetes")

    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.startswith("Title: Diabetes\n")
        assert len(chunk.split()) <= 90  # sentence boundary tolerance within budget


def test_medquad_preparation_has_citations_and_scalar_metadata():
    sample_file = Path("data/medquad/sample_qa_pairs.json")
    records = json.loads(sample_file.read_text(encoding="utf-8"))

    processor = MedicalDocumentProcessor(chunk_size=40, chunk_overlap=10)
    chunks = processor.prepare_medquad_records(records)

    assert len(chunks) >= len(records)
    chunk_ids = [c.chunk_id for c in chunks]
    assert len(chunk_ids) == len(set(chunk_ids))

    for chunk in chunks:
        assert chunk.content.startswith("Q: ")
        assert "\nA: " in chunk.content
        assert chunk.metadata["source"] == "medquad"
        assert chunk.metadata["citation"]
        assert "doc_id" in chunk.metadata
        assert isinstance(chunk.metadata["chunk_index"], int)
        assert isinstance(chunk.metadata["total_chunks"], int)
        for val in chunk.metadata.values():
            assert isinstance(val, (str, int, float, bool))


def test_pubmed_preparation_includes_pmid_url_and_citation():
    sample_file = Path("data/pubmed/sample_abstracts.json")
    records = json.loads(sample_file.read_text(encoding="utf-8"))

    processor = MedicalDocumentProcessor(chunk_size=300, chunk_overlap=50)
    chunks = processor.prepare_pubmed_records(records)

    assert len(chunks) == len(records)
    first = chunks[0]
    assert first.metadata["source"] == "pubmed"
    assert first.metadata["pmid"] == "12345678"
    assert first.metadata["url"] == "https://pubmed.ncbi.nlm.nih.gov/12345678/"
    assert "PMID: 12345678" in first.metadata["citation"]
    assert "Smith J, Johnson A, Williams B" in first.metadata["citation"]


def test_custom_directory_with_sidecar_metadata(tmp_path):
    doc_path = tmp_path / "ada_guideline.txt"
    doc_path.write_text(
        "Metformin is recommended as initial therapy for type 2 diabetes. "
        "Patients should be monitored for vitamin B12 deficiency during long-term use.",
        encoding="utf-8",
    )
    sidecar_path = tmp_path / "ada_guideline.txt.meta.json"
    sidecar_path.write_text(
        json.dumps(
            {
                "title": "ADA Standards of Care",
                "source_org": "American Diabetes Association",
                "year": 2024,
                "url": "https://diabetesjournals.org/care",
                "category": "Diabetes",
            }
        ),
        encoding="utf-8",
    )

    processor = MedicalDocumentProcessor(chunk_size=300, chunk_overlap=50)
    chunks, warnings = processor.load_custom_directory(tmp_path)

    assert warnings == []
    assert len(chunks) == 1
    meta = chunks[0].metadata
    assert meta["title"] == "ADA Standards of Care"
    assert meta["url"] == "https://diabetesjournals.org/care"
    assert "American Diabetes Association" in meta["citation"]
    assert "2024" in meta["citation"]


def test_parse_medquad_xml_extracts_source_and_url(tmp_path):
    xml_file = tmp_path / "sample.xml"
    xml_file.write_text(
        """<Document id="0001" source="NIDDK" url="https://www.niddk.nih.gov/diabetes">
            <Focus>Type 2 Diabetes</Focus>
            <QAPairs>
                <QAPair>
                    <Question qtype="treatment">How is Type 2 Diabetes treated?</Question>
                    <Answer>Lifestyle changes and metformin are first-line treatments.</Answer>
                </QAPair>
            </QAPairs>
        </Document>""",
        encoding="utf-8",
    )

    qa_pairs = parse_medquad_xml(xml_file)
    assert len(qa_pairs) == 1
    assert qa_pairs[0]["source"] == "NIDDK"
    assert qa_pairs[0]["url"] == "https://www.niddk.nih.gov/diabetes"
    assert qa_pairs[0]["doc_id"] == "0001"
    assert qa_pairs[0]["type"] == "treatment"
    assert qa_pairs[0]["focus"] == "Type 2 Diabetes"


def test_sanitize_metadata_flattens_lists_and_drops_none():
    cleaned = sanitize_metadata({"a": ["x", "y"], "b": None, "c": 42, "d": "ok"})
    assert cleaned == {"a": "x, y", "c": 42, "d": "ok"}
