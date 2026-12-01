"""Pure-function tests for the AI engine (no database or API client needed)."""

from app.ai.engine import contains_whole_term


def test_search_terms_match_whole_words_only():
    """'iron' must not match inside 'environmental', but multi-word and punctuated terms still match."""
    assert contains_whole_term("iron", "iron deficiency anemia")
    assert not contains_whole_term("iron", "environmental exposure")
    assert contains_whole_term("blood pressure", "elevated blood pressure reading")
    assert contains_whole_term("alt (sgpt)", "alt (sgpt): 88 u/l")
    assert not contains_whole_term("tb", "tablet taken daily")
