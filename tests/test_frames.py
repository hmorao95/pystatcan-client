"""Tests for :mod:`pystatcan.frames`."""

from __future__ import annotations

from pystatcan import frames


def test_empty_data_has_the_columns() -> None:
    """An empty result keeps the data-point columns."""
    empty = frames._empty_data()
    assert empty.empty
    assert list(empty.columns) == frames._DATA_COLUMNS
