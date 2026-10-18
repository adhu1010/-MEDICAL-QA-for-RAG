from backend.generators import AnswerGenerator
from backend.models import (
    FusedEvidence,
    GeneratedAnswer,
    MedicalEntity,
    ProcessedQuery,
    QueryType,
    RetrievedEvidence,
    RetrievalStrategy,
    UserMode,
)
from backend.safety import SafetyReflector


def _query() -> ProcessedQuery:
    return ProcessedQuery(
        original_question="What are the side effects of Metformin?",
        normalized_question="What are the side effects of Metformin",
        entities=[
            MedicalEntity(
                text="Metformin",
                entity_type="DRUG",
                confidence=0.9,
            )
        ],
        query_type=QueryType.CONTEXTUAL,
        suggested_strategy=RetrievalStrategy.SPARSE_ONLY,
        detected_mode=UserMode.PATIENT,
    )


def _evidence() -> FusedEvidence:
    return FusedEvidence(
        evidences=[
            RetrievedEvidence(
                source_type="sparse",
                content=(
                    "Question: What are the side effects of Metformin?\n"
                    "Answer: Common side effects include nausea, vomiting, and diarrhea."
                ),
                confidence=0.95,
                metadata={"source": "MedQuAD", "category": "Diabetes"},
            )
        ],
        combined_confidence=0.9,
        fusion_method="single_source",
        metadata={"support_score": 0.9},
    )


def test_fallback_generation_is_extractive_and_removes_question_wrapper():
    generator = AnswerGenerator(model_type="fallback")
    answer = generator.generate(_query(), _evidence(), UserMode.PATIENT)

    assert answer.metadata["answer_mode"] == "extractive"
    assert "Question:" not in answer.answer
    assert "nausea" in answer.answer.lower()
    assert "consult" in answer.answer.lower()


def test_safety_reflector_rejects_unsupported_claims():
    reflector = SafetyReflector()
    answer = GeneratedAnswer(
        answer="Metformin causes blindness.",
        confidence=0.9,
        sources=[],
    )

    check = reflector.validate(
        answer,
        ["Metformin commonly causes nausea and diarrhea."],
        is_patient_mode=False,
        query_entities=["Metformin"],
    )

    assert not check.is_safe
    assert any("not supported by evidence" in issue for issue in check.issues)
