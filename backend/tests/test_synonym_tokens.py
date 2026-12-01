"""Pure-function tests for the AI engine (no database or API client needed)."""

from app.ai.engine import parse_natural_language_query


def test_short_clinical_abbreviations_survive_keyword_filter():
    """Abbreviations like BP and TB are <=2 chars but must still expand through SYNONYM_MAP."""
    parsed = parse_natural_language_query("Show BP readings")
    assert "bp" in parsed["extracted_keywords"]
    assert "hypertension" in parsed["expanded_clinical_terms"]
    assert "blood pressure" in parsed["expanded_clinical_terms"]

    tb = parse_natural_language_query("any TB history?")
    assert "tuberculosis" in tb["expanded_clinical_terms"]
