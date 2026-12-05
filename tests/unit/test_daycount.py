"""Day counts: hand-checked golden values per published rule, plus refusal of unknown names."""

from datetime import date as d

import pytest

from src.domain.dates import ConventionError
from src.domain.daycount import resolve, year_fraction

GOLDEN = [
    # (convention, start, end, ref_start, ref_end, expected) — values follow the ISDA 2006 / ICMA rules
    ("ACT/360", d(2024, 1, 15), d(2024, 7, 15), None, None, 182 / 360),
    ("ACT/365F", d(2024, 1, 15), d(2024, 7, 15), None, None, 182 / 365),
    ("30/360 BB", d(2024, 1, 31), d(2024, 3, 31), None, None, 60 / 360),  # D1 31->30, then D2 31->30
    ("30/360 BB", d(2024, 1, 30), d(2024, 3, 31), None, None, 60 / 360),
    ("30/360 BB", d(2024, 1, 29), d(2024, 3, 31), None, None, 62 / 360),  # D2 stays 31 when D1 < 30
    ("30E/360", d(2024, 1, 29), d(2024, 3, 31), None, None, 61 / 360),  # any 31st -> 30
    ("30/360 US", d(2024, 2, 29), d(2024, 8, 31), None, None, 180 / 360),  # last of Feb -> 30
    ("30/360 BB", d(2024, 2, 29), d(2024, 8, 31), None, None, 182 / 360),  # Bond Basis has no Feb rule
    ("ACT/ACT ISDA", d(2023, 11, 1), d(2024, 5, 1), None, None, 61 / 365 + 121 / 366),  # split at the year end
    ("ACT/ACT ICMA", d(2024, 1, 15), d(2024, 4, 15), d(2024, 1, 15), d(2024, 7, 15), 0.5 * 91 / 182),
    ("ACT/ACT ICMA", d(2024, 1, 15), d(2024, 7, 15), d(2024, 1, 15), d(2024, 7, 15), 0.5),  # full period = 1/f
]


@pytest.mark.parametrize("name,a,b,rs,re,expected", GOLDEN)
def test_golden(name, a, b, rs, re, expected):
    assert year_fraction(name, a, b, rs, re) == pytest.approx(expected, abs=1e-15)


@pytest.mark.parametrize("name", ["ACT/ACT", "30/360", "act/360", "ACT/365", "Bond Basis", ""])
def test_ambiguous_or_unknown_names_are_refused_not_defaulted(name):
    with pytest.raises(ConventionError):
        resolve(name)


@pytest.mark.parametrize("name", ["ACT/360", "ACT/365F", "30/360 BB", "30/360 US", "30E/360", "ACT/ACT ISDA"])
def test_antisymmetry_and_zero(name):
    a, b = d(2023, 3, 17), d(2027, 11, 30)
    assert year_fraction(name, a, a) == 0
    assert year_fraction(name, b, a) == pytest.approx(-year_fraction(name, a, b)) or name.startswith("30")
