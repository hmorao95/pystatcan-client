"""This module tests :mod:`pystatcan.frames`."""

from __future__ import annotations  # For postponed evaluation of annotations

from pystatcan import frames  # For the frame helpers under test


def test_empty_data_has_the_columns() -> None:
    """This function checks that an empty result keeps the data-point columns."""
    empty = frames._empty_data()
    assert empty.empty
    assert list(empty.columns) == frames._DATA_COLUMNS


def test_spanned_names_the_periods_that_end_in_another_year() -> None:
    """This function checks that only series with a second year are named, with their latest period."""

    def series(vector: int, *periods: tuple[str, str]) -> dict[str, object]:
        points = [{"refPer": start, "refPer2": end} for start, end in periods]
        return {
            "vectorId": vector,
            "productId": 35100003,
            "coordinate": "1.12.0.0.0.0.0.0.0.0",
            "vectorDataPoint": points,
        }

    raw = frames._points(
        [
            series(7, ("2023-01-01", "2024-01-01"), ("2022-01-01", "2023-01-01")),
            series(8, ("2023-01-01", ""), ("2024-01-01", "2024-01-01")),
            series(9, ("2026-08-03", "2026-08-09")),
            series(0, ("2015-01-01", "2018-01-01")),
        ]
    )
    assert frames._spanned(raw) == [
        "v7 (2023/2024)",
        "table 35100003 1.12.0.0.0.0.0.0.0.0 (2015/2018)",
    ]


def test_vector_zero_names_no_series() -> None:
    """This function checks that vector 0 is read as "no vector": the table and coordinate name the series."""
    obj = {"productId": 98100001, "coordinate": "1.1.0.0.0.0.0.0.0.0", "vectorId": 0}
    assert frames._series_key(obj) == (98100001, "1.1.0.0.0.0.0.0.0.0")
    assert frames._series_key({**obj, "vectorId": 7}) == 7
    assert frames._vector_name(0) is None
    assert frames._vector_name(7) == "v7"
