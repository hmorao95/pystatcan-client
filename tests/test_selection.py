"""This module tests :mod:`pystatcan.selection`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import Any  # For untyped bad arguments

import pytest  # For parametrize and raises

import pystatcan  # For the table number formatter
from fakes import CPI, LFS  # For the CPI and LFS vectors
from pystatcan import (
    selection,  # For the argument helpers under test
)


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("v41690973", [CPI]),
        (CPI, [CPI]),
        ("V41690973, 2062811", [CPI, LFS]),
        (["v41690973", "v41690973;v2062811"], [CPI, LFS]),
        (("v1", 2), [1, 2]),
    ],
)
def test_vector_ids(given: object, expected: list[int]) -> None:
    """This function checks that vectors are read in every spelling, repeats dropped."""
    assert selection._vector_ids(given) == expected


@pytest.mark.parametrize("bad", ["x1", "v0", "", True, "v1.5"])
def test_vector_ids_bad(bad: object) -> None:
    """This function checks that non-vectors are refused."""
    with pytest.raises(ValueError, match="vector"):
        selection._vector_ids(bad)


@pytest.mark.parametrize(
    "given", [18100004, "18100004", "18-10-0004-01", "1810000401", " 18-10-0004 "]
)
def test_product_id(given: object) -> None:
    """This function checks that table numbers are read in every spelling."""
    assert selection._product_id(given) == 18100004
    assert pystatcan.table_number(given) == "18-10-0004-01"


@pytest.mark.parametrize("bad", ["1810", "abc", True, 123456789])
def test_product_id_bad(bad: object) -> None:
    """This function checks that non-tables are refused."""
    with pytest.raises(ValueError, match="table number"):
        selection._product_id(bad)


def test_coordinates() -> None:
    """This function checks that coordinates are padded to ten positions; numbers are read too."""
    assert selection._coordinates("2.2") == ["2.2.0.0.0.0.0.0.0.0"]
    assert selection._coordinates(2.2) == ["2.2.0.0.0.0.0.0.0.0"]
    assert selection._coordinates("2.2; 2.3 ,2.2") == [
        "2.2.0.0.0.0.0.0.0.0",
        "2.3.0.0.0.0.0.0.0.0",
    ]
    with pytest.raises(ValueError, match="coordinate"):
        selection._coordinates("2.x")
    with pytest.raises(ValueError, match="coordinate"):
        selection._coordinates(".".join(["1"] * 11))
    with pytest.raises(ValueError, match="No coordinate"):
        selection._coordinates("")


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_periods_bad(bad: Any) -> None:
    """This function checks that the number of periods must be a positive int."""
    with pytest.raises(ValueError, match="periods"):
        selection._periods(bad)
