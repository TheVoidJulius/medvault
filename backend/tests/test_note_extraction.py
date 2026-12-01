"""Pure-function tests for the AI engine (no database or API client needed)."""



def test_combination_medication_matches_by_first_component():
    """'Budesonide/Formoterol Inhaler' must match a note that only says 'budesonide'."""
    from app.ai.engine import extract_structured_clinical_note

    result = extract_structured_clinical_note("Continue budesonide twice daily for asthma control.")
    names = [m["medication"] for m in result.mentioned_medications]
    assert "Budesonide/Formoterol Inhaler" in names
