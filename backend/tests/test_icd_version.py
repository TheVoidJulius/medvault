"""Pure-function tests for the AI engine (no database or API client needed)."""

import pytest

from app.ai.engine import icd_system


@pytest.mark.parametrize(
    "code, expected",
    [
        ("401.9", "ICD-9"),
        ("V70.7", "ICD-9"),
        ("V45.81", "ICD-9"),
        ("E879.0", "ICD-9"),
        ("E43", "ICD-10"),
        ("E46", "ICD-10"),
        ("E11.9", "ICD-10"),
        ("V49.9XXA", "ICD-10"),
        ("V86.09XS", "ICD-10"),
        ("I10", "ICD-10"),
    ],
)
def test_icd_system_detection(code, expected):
    assert icd_system(code) == expected
