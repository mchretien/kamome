from __future__ import annotations

import pytest

from kamome.domain import setup_code


def test_generated_codes_are_well_formed() -> None:
    for _ in range(200):
        code = setup_code.generate()
        assert len(code) == 9 and code[4] == "-"
        assert setup_code.normalize(code) == code.replace("-", "")


def test_codes_are_random() -> None:
    assert len({setup_code.generate() for _ in range(50)}) == 50


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("acde-fghj", "ACDEFGHJ"),
        ("  ACDE FGHJ ", "ACDEFGHJ"),
        ("ACDEFGHJ", "ACDEFGHJ"),
        ("ACDE-FGH", ""),  # too short
        ("ACDE-FGH0", ""),  # ambiguous character not in alphabet
        ("", ""),
    ],
)
def test_normalize(raw: str, expected: str) -> None:
    assert setup_code.normalize(raw) == expected
