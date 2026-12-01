"""Pure-function tests for the AI engine (no database or API client needed)."""

from datetime import datetime, timezone

import pytest

from app.ai.engine import parse_natural_language_query


@pytest.mark.parametrize(
    "question, unit_days, count",
    [
        ("labs in the last four years", 365, 4),
        ("labs in the last eight years", 365, 8),
        ("labs in the last ten years", 365, 10),
        ("labs in the last twelve years", 365, 12),
        ("labs in the last seven months", 30, 7),
        ("labs in the last eleven months", 30, 11),
        ("labs in the last nine months", 30, 9),
    ],
)
def test_relative_date_number_words_one_to_twelve(question, unit_days, count):
    date_from = parse_natural_language_query(question)["date_from"]
    assert date_from is not None
    start = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    elapsed_days = (datetime.now(timezone.utc) - start).days
    assert abs(elapsed_days - unit_days * count) <= 2
