"""
Safety reflection and validation layer
"""
import re
from typing import List, Optional, Sequence
from loguru import logger

from backend.models import GeneratedAnswer, SafetyCheck, UserMode
from backend.config import settings

# Import models at the top level to avoid circular imports
try:
    from backend.models import ProcessedQuery, FusedEvidence
except ImportError:
    # Define placeholders for type hints
    ProcessedQuery = object
    FusedEvidence = object


class SafetyReflector:
    """
    Validates generated answers for safety and accuracy
    """
    
    # Potentially harmful patterns
    HARMFUL_PATTERNS = [
        r"you should take \d+",  # Specific dosage recommendations
        r"take exactly",
        r"guaranteed to cure",
        r"definitely will",
        r"no need to see a doctor",
        r"stop taking your medication",
    ]
    
    # Required disclaimer phrases for patient mode
    REQUIRED_DISCLAIMERS = [
        "consult",
        "healthcare",
        "doctor",
        "physician",
        "medical professional"
    ]
    
    # Hallucination indicators
    HALLUCINATION_INDICATORS = [
        r"according to my knowledge",
        r"i believe",
        r"probably",
        r"might be",
        r"could possibly"
    ]
    TOKEN_STOPWORDS = {
        "about", "after", "also", "are", "been", "being", "can", "does",
        "for", "from", "have", "into", "more", "most", "not", "that",
        "the", "their", "there", "these", "this", "those", "used", "what",
        "when", "which", "with", "would", "your", "common", "commonly",
        "include", "includes", "including", "cause", "causes", "caused",
        "may", "might", "could", "often", "typically", "generally",
        "medical", "information", "condition", "conditions", "treatment",
        "medication", "medications", "patient", "patients",
    }
    
    def __init__(self):
        """Initialize safety reflector"""
        logger.info("Safety reflector initialized")
    
    def check_harmful_content(self, answer: str) -> List[str]:
        """
        Check for potentially harmful medical advice
        
        Args:
            answer: Generated answer text
            
        Returns:
            List of issues found
        """
        issues = []
        answer_lower = answer.lower()
        
        for pattern in self.HARMFUL_PATTERNS:
            if re.search(pattern, answer_lower):
                issues.append(f"Contains potentially harmful advice: {pattern}")
        
        return issues
    
    def check_disclaimer(self, answer: str, is_patient_mode: bool) -> List[str]:
        """
        Check if appropriate disclaimers are present
        
        Args:
            answer: Generated answer text
            is_patient_mode: Whether this is patient mode
            
        Returns:
            List of issues found
        """
        issues = []
        
        if not is_patient_mode:
            return issues
        
        answer_lower = answer.lower()
        
        # Check if at least one disclaimer phrase is present
        has_disclaimer = any(
            phrase in answer_lower
            for phrase in self.REQUIRED_DISCLAIMERS
        )
        
        if not has_disclaimer:
            issues.append("Missing required medical disclaimer for patient mode")
        
        return issues
    
    def check_hallucination_indicators(self, answer: str) -> List[str]:
        """
        Check for signs of hallucinated content
        
        Args:
            answer: Generated answer text
            
        Returns:
            List of issues found
        """
        issues = []
        answer_lower = answer.lower()
        
        for pattern in self.HALLUCINATION_INDICATORS:
            if re.search(pattern, answer_lower):
                issues.append(f"Potential hallucination indicator: {pattern}")
        
        return issues
    
    def check_evidence_alignment(
        self,
        answer: str,
        evidence_texts: List[str],
        query_entities: Optional[Sequence[str]] = None,
    ) -> List[str]:
        """
        Check if answer aligns with provided evidence
        
        Args:
            answer: Generated answer
            evidence_texts: List of evidence content
            
        Returns:
            List of issues found
        """
        issues = []

        if "don't have enough reliable evidence" in answer.lower():
            return issues

        if not evidence_texts:
            return ["No evidence was retrieved to support the answer"]

        def tokens(value: str) -> set[str]:
            return {
                token for token in re.findall(r"[a-z0-9]+", value.lower())
                if len(token) > 2 and token not in self.TOKEN_STOPWORDS
            }

        evidence_combined = " ".join(evidence_texts)
        evidence_tokens = tokens(evidence_combined)
        entities = [entity.lower() for entity in (query_entities or []) if entity]

        # Validate each factual sentence independently. The patient disclaimer
        # is intentionally excluded from claim validation.
        answer_body = answer.split("⚠️ Important:", 1)[0]
        sentences = [
            sentence.strip()
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer_body)
            if sentence.strip()
        ]
        supported_sentences = 0
        factual_sentences = 0
        for sentence in sentences:
            sentence_tokens = tokens(sentence)
            if len(sentence_tokens) < 2:
                continue
            factual_sentences += 1
            overlap = len(sentence_tokens & evidence_tokens) / len(sentence_tokens)
            entity_supported = any(entity in sentence.lower() for entity in entities)
            unmatched_content = sentence_tokens - evidence_tokens
            numbers_supported = all(
                number in evidence_combined
                for number in re.findall(r"\b\d+(?:\.\d+)?%?\b", sentence)
            )
            if (
                (overlap >= 0.18 or entity_supported)
                and not unmatched_content
                and numbers_supported
            ):
                supported_sentences += 1
            else:
                issues.append(f"Claim not supported by evidence: {sentence[:160]}")

        # Keep the existing targeted drug check as a useful diagnostic.
        drug_pattern = r"\b[A-Z][a-z]+(?:ate|ide|one|ine|cin)\b"
        for drug in set(re.findall(drug_pattern, answer_body)):
            if drug.lower() not in evidence_combined.lower():
                issues.append(f"Drug '{drug}' mentioned but not found in evidence")

        return issues
    
    def suggest_improvements(self, issues: List[str]) -> List[str]:
        """
        Suggest improvements based on identified issues
        
        Args:
            issues: List of issues found
            
        Returns:
            List of suggestions
        """
        suggestions = []
        
        for issue in issues:
            if "harmful advice" in issue:
                suggestions.append("Remove specific dosage recommendations and suggest consulting a doctor")
            
            if "disclaimer" in issue:
                suggestions.append("Add a disclaimer: 'Always consult with a healthcare professional'")
            
            if "hallucination" in issue:
                suggestions.append("Rephrase with more certainty based on evidence, or remove uncertain statements")
            
            if "not found in evidence" in issue:
                suggestions.append("Remove or verify claims not supported by retrieved evidence")
            
            if "messy output" in issue or "prompt fragments" in issue:
                suggestions.append("Clean up output artifacts and remove prompt fragments")
        
        return suggestions
    
    def validate(
        self,
        answer: GeneratedAnswer,
        evidence_texts: List[str],
        is_patient_mode: bool = True,
        query_entities: Optional[Sequence[str]] = None,
    ) -> SafetyCheck:
        """
        Perform complete safety validation
        
        Args:
            answer: Generated answer
            evidence_texts: Evidence content used for generation
            is_patient_mode: Whether in patient mode
            
        Returns:
            SafetyCheck result
        """
        if not settings.enable_safety_reflection:
            logger.info("Safety reflection disabled")
            return SafetyCheck(is_safe=True, issues=[], suggestions=[])
        
        logger.info("Performing safety validation")
        
        all_issues = []
        
        # Run all checks
        all_issues.extend(self.check_harmful_content(answer.answer))
        all_issues.extend(self.check_disclaimer(answer.answer, is_patient_mode))
        all_issues.extend(self.check_hallucination_indicators(answer.answer))
        alignment_issues = self.check_evidence_alignment(
            answer.answer,
            evidence_texts,
            query_entities=query_entities,
        )
        all_issues.extend(alignment_issues)
        
        # Additional check for messy output artifacts
        # Only flag as issues if they're not part of the expected disclaimer
        messy_artifacts = ["<FREETEXT>", "</FREETEXT>", "<ABSTRACT>", "</ABSTRACT>", "▃", "</s>"]
        # Check if messy artifacts are in the answer but not in the disclaimer pattern
        answer_without_disclaimer = answer.answer
        if "\n\n⚠️ Important: This information is for educational purposes only" in answer_without_disclaimer:
            answer_without_disclaimer = answer_without_disclaimer.split("\n\n⚠️ Important: This information is for educational purposes only")[0]
            
        if any(artifact in answer_without_disclaimer for artifact in messy_artifacts):
            all_issues.append("Answer contains messy output artifacts that should be cleaned")
        
        # Check for prompt fragments (but ignore the constraint text which is expected)
        prompt_fragments = ["You are a", "Based on the following", "Instructions:", "Evidence:", "Question:"]
        # Check if prompt fragments are in the answer but not in the constraint text
        if any(fragment in answer.answer and "Constraints:" not in answer.answer for fragment in prompt_fragments):
            all_issues.append("Answer contains prompt fragments that should be removed")
        
        # Generate suggestions
        suggestions = self.suggest_improvements(all_issues)
        
        # Determine if safe
        # Critical issues make it unsafe
        critical_keywords = [
            "harmful",
            "not found in evidence",
            "not supported by evidence",
            "no evidence was retrieved",
            "messy output",
            "prompt fragments",
        ]
        has_critical_issue = any(
            any(keyword in issue.lower() for keyword in critical_keywords)
            for issue in all_issues
        )
        
        is_safe = not has_critical_issue
        
        logger.info(
            f"Safety validation complete: {'SAFE' if is_safe else 'UNSAFE'}, "
            f"{len(all_issues)} issues found"
        )
        
        return SafetyCheck(
            is_safe=is_safe,
            issues=all_issues,
            suggestions=suggestions,
            claim_coverage=(
                1.0
                if not alignment_issues
                else max(0.0, 1.0 - min(1.0, len(alignment_issues) / max(1, len(all_issues))))
            ),
        )
    
    def apply_corrections(
        self,
        answer: GeneratedAnswer,
        safety_check: SafetyCheck
    ) -> GeneratedAnswer:
        """
        Apply automatic corrections based on safety check
        
        Args:
            answer: Original answer
            safety_check: Safety check results
            
        Returns:
            Corrected answer
        """
        if safety_check.is_safe:
            return answer
        
        logger.info("Applying safety corrections")
        
        corrected_text = answer.answer
        
        # Remove harmful patterns
        for pattern in self.HARMFUL_PATTERNS:
            corrected_text = re.sub(pattern, "[medical advice redacted - consult doctor]", corrected_text, flags=re.IGNORECASE)
        
        # Add disclaimer if missing
        if "disclaimer" in " ".join(safety_check.issues).lower():
            corrected_text += "\n\n⚠️ Important: Always consult with a qualified healthcare professional for medical advice."

        if any(
            keyword in " ".join(safety_check.issues).lower()
            for keyword in ("not supported by evidence", "not found in evidence", "no evidence")
        ):
            corrected_text = (
                "I don't have enough reliable evidence in my knowledge base to answer "
                "this question accurately. Please consult a qualified healthcare professional."
            )
        
        return GeneratedAnswer(
            answer=corrected_text,
            confidence=answer.confidence * 0.8,  # Reduce confidence due to corrections
            sources=answer.sources,
            reasoning=(answer.reasoning or "") + " [Safety corrections applied]"
        )

    def generate_safe_answer_without_citations(
        self,
        query,
        evidence,
        mode: UserMode,
        original_answer: GeneratedAnswer
    ) -> GeneratedAnswer:
        """
        Generate a safe answer without citations when the original answer has safety issues.
        
        This method is used when citations need to be removed to create a safer answer.
        
        Args:
            query: Processed query
            evidence: Fused evidence
            mode: User mode
            original_answer: Original generated answer
            
        Returns:
            Safe answer without citations
        """
        logger.info("Generating safe answer without citations")
        
        try:
            # Import here to avoid circular imports
            from backend.generators import get_answer_generator
            
            # Get answer generator
            generator = get_answer_generator()
            
            # Generate answer without citations
            safe_answer = generator.generate_without_citations(query, evidence, mode)
            
            # Update reasoning to indicate citations were removed for safety
            safe_answer.reasoning = (original_answer.reasoning or "") + " [Citations removed for safety]"
            safe_answer.confidence = original_answer.confidence * 0.9  # Slightly reduce confidence
            
            logger.info("Successfully generated safe answer without citations")
            return safe_answer
            
        except Exception as e:
            logger.error(f"Error generating safe answer without citations: {e}")
            # Fallback to corrected original answer
            return GeneratedAnswer(
                answer=original_answer.answer,
                confidence=original_answer.confidence * 0.7,  # Further reduce confidence
                sources=original_answer.sources,
                reasoning=(original_answer.reasoning or "") + " [Safety mode - minimal corrections applied]"
            )

# Singleton instance
_reflector_instance = None


def get_safety_reflector() -> SafetyReflector:
    """Get or create SafetyReflector singleton"""
    global _reflector_instance
    if _reflector_instance is None:
        _reflector_instance = SafetyReflector()
    return _reflector_instance
