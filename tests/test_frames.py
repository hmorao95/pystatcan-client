"""This module tests :mod:`pystatcan.frames`."""

from __future__ import annotations  # For postponed evaluation of annotations

from pystatcan import frames  # For the frame helpers under test


def test_empty_data_has_the_columns() -> None:
    """This function checks that an empty result keeps the data-point columns."""
    empty = frames._empty_data()
    assert empty.empty
    assert list(empty.columns) == frames._DATA_COLUMNS
