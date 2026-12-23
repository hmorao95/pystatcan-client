"""This module tests :mod:`pystatcan.frames`."""

from __future__ import annotations  # For postponed evaluation of annotations

from pystatcan import frames  # For the frame helpers under test


def test_empty_data_has_the_columns() -> None:
    """This function checks that an empty result keeps the data-point columns."""
    empty = frames._empty_data()
    assert empty.empty
    assert list(empty.columns) == frames._DATA_COLUMNS


def test_vector_zero_names_no_series() -> None:
    """This function checks that vector 0 is read as "no vector": the table and coordinate name the series."""
    obj = {"productId": 98100001, "coordinate": "1.1.0.0.0.0.0.0.0.0", "vectorId": 0}
    assert frames._series_key(obj) == (98100001, "1.1.0.0.0.0.0.0.0.0")
    assert frames._series_key({**obj, "vectorId": 7}) == 7
    assert frames._vector_name(0) is None
    assert frames._vector_name(7) == "v7"
