"""This module handles the data-point frames: the long frame and its columns, the code lookups, the scaling and the tidy shape. No HTTP."""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For dropping "in <factor>" from units
from typing import TYPE_CHECKING, Any  # For type-only imports and untyped JSON values

import pandas as pd  # For building and typing DataFrames
from wrapkit.frames import tidy_frame  # For the shared tidy shape

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping  # For iterable and mapping type hints

    # polars is an optional extra, imported lazily at runtime (as_polars).

# Columns of a data frame (the default shape), in order.
_DATA_COLUMNS = [
    "date",
    "vector",
    "table",
    "coordinate",
    "title",
    "frequency",
    "value",
    "unit",
    "scalar_factor",
    "scalar_factor_code",
    "decimals",
    "symbol",
    "status",
    "suppressed",
    "release_time",
]

# Dimensions of the tidy shape (date, these, value, unit).
_TIDY_DIMS = ["vector", "table", "coordinate", "title"]

# Row key of a stored extract, and the values compared for revisions.
_KEY = ["vector", "date"]
_COMPARED = ["value", "symbol", "status", "scalar_factor_code"]

# What names a series: its vector number or, for a series without a vector,
# its table's product id and its coordinate.
type _SeriesKey = int | tuple[int, str]


# --------------------------------------------------------------------------- #
# Series
# --------------------------------------------------------------------------- #
def _series_key(obj: Mapping[str, Any]) -> _SeriesKey:
    """
    This function returns the key that names a series.

    The WDS answers vector 0 for every series of a table without vectors (such
    as the 2021 census tables), so 0 names no series.

    Args:
        obj (Mapping[str, Any]): An object of a data or series-information
            answer.

    Returns:
        _SeriesKey: The vector number, or the product id and coordinate when
        the series has no vector.
    """
    vector = int(obj["vectorId"])
    return vector or (int(obj["productId"]), str(obj["coordinate"]))


def _vector_name(vector_id: object) -> str | None:
    """
    This function spells a vector number as Statistics Canada prints it.

    Args:
        vector_id (object): The ``vectorId`` of an answer.

    Returns:
        str | None: For example ``"v41690973"``; ``None`` for 0, which means
        that the series has no vector.
    """
    number = int(str(vector_id))
    return f"v{number}" if number else None


def _place(key: _SeriesKey) -> str:
    """
    This function returns the text that sorts series without a vector by coordinate.

    Args:
        key (_SeriesKey): The key of a series.

    Returns:
        str: The coordinate with each member id padded with zeros, so that
        ``2.1`` sorts before ``10.1``; empty for a series with a vector.
    """
    if not isinstance(key, tuple):
        return ""
    return ".".join(part.zfill(10) for part in key[1].split("."))


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _points(objects: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    """
    This function flattens series objects with ``vectorDataPoint`` lists into raw rows.

    Args:
        objects (Iterable[Mapping[str, Any]]): Objects of a data answer.

    Returns:
        pd.DataFrame: One row per data point with the raw codes.
    """
    rows = [
        {
            "vector_id": int(obj["vectorId"]),
            "series": _series_key(obj),
            "table": f"{int(obj['productId']):08d}",
            "coordinate": obj.get("coordinate"),
            "ref_per": point.get("refPer"),
            # Blank unless the period runs into another year.
            "ref_per_end": point.get("refPer2") or None,
            "value": point.get("value"),
            "decimals": point.get("decimals"),
            "scalar_factor_code": point.get("scalarFactorCode"),
            "symbol_code": point.get("symbolCode"),
            "status_code": point.get("statusCode"),
            "security_level_code": point.get("securityLevelCode"),
            "release_time": point.get("releaseTime"),
            "frequency_code": point.get("frequencyCode"),
        }
        for obj in objects
        for point in obj.get("vectorDataPoint") or []
    ]
    return pd.DataFrame(rows, columns=list(rows[0]) if rows else ["vector_id"])


def _spanned(raw: pd.DataFrame) -> list[str]:
    """
    This function names the series whose reference periods run into another year.

    The WDS gives the first and the last year of a fiscal, school or
    multi-year period; the ``date`` column holds the first one only.

    Args:
        raw (pd.DataFrame): Rows from :func:`_points`.

    Returns:
        list[str]: Each such series with its latest period, for example
        ``"v32164132 (2023/2024)"``.
    """
    first, last = (raw[c].astype(str).str[:4] for c in ("ref_per", "ref_per_end"))
    rows = raw[raw["ref_per_end"].notna() & first.ne(last)]
    latest = rows.sort_values("ref_per").drop_duplicates("series", keep="last")
    latest = latest.sort_index()  # In the order of the answer again.
    return [
        f"{_vector_name(vector) or f'table {table} {coordinate}'} "
        f"({str(start)[:4]}/{str(end)[:4]})"
        for vector, table, coordinate, start, end in zip(
            latest["vector_id"],
            latest["table"],
            latest["coordinate"],
            latest["ref_per"],
            latest["ref_per_end"],
            strict=True,
        )
    ]


def _empty_data() -> pd.DataFrame:
    """
    This function returns an empty data frame with the default columns and dtypes.

    Returns:
        pd.DataFrame: No rows.
    """
    frame = pd.DataFrame({c: pd.Series(dtype="string") for c in _DATA_COLUMNS})
    frame["date"] = pd.Series(dtype="datetime64[ns]")
    frame["release_time"] = pd.Series(dtype="datetime64[ns]")
    frame["value"] = pd.Series(dtype="float64")
    for col in ("scalar_factor_code", "decimals"):
        frame[col] = pd.Series(dtype="Int64")
    frame["suppressed"] = pd.Series(dtype="boolean")
    return frame


def _code_map(
    rows: Iterable[Mapping[str, Any]], code: str, text: str
) -> dict[str, str | None]:
    """
    This function builds a code -> text lookup from a code set.

    Args:
        rows (Iterable[Mapping[str, Any]]): The code set's rows.
        code (str): The code field.
        text (str): The text field.

    Returns:
        dict[str, str | None]: Text by code, codes as strings.
    """
    return {str(row[code]): row.get(text) for row in rows}


def _mapped(codes: pd.Series, lookup: Mapping[str, str | None]) -> pd.Series:
    """
    This function maps integer codes to text through a lookup; unknown codes stay missing.

    Args:
        codes (pd.Series): The codes.
        lookup (Mapping[str, str | None]): Text by code.

    Returns:
        pd.Series: The text, as ``string``.
    """
    text = codes.map(lambda c: None if pd.isna(c) else lookup.get(str(int(c))))
    return text.astype("string")


def _drop_factor(unit: pd.Series, factor: pd.Series) -> pd.Series:
    """
    This function removes a trailing "in <factor>" from units, once values are scaled.

    Args:
        unit (pd.Series): Units, such as ``Persons in thousands``.
        factor (pd.Series): The published scalar factors, such as
            ``thousands``.

    Returns:
        pd.Series: The units without the factor (``Persons``), as ``string``.
    """
    cleaned = [
        re.sub(rf"\s+in\s+{re.escape(f)}$", "", u, flags=re.IGNORECASE)
        if isinstance(u, str) and isinstance(f, str)
        else u
        for u, f in zip(unit.astype(object), factor.astype(object), strict=True)
    ]
    return pd.Series(cleaned, index=unit.index, dtype="string")


def _tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    This function puts a data frame into the shared tidy shape.

    The unit names the scalar factor when it is not "units" and the unit does
    not already name it, as in ``Dollars (millions)`` (but ``Persons in
    thousands`` stays as is), so no information is lost.

    Args:
        frame (pd.DataFrame): A frame in the default shape.

    Returns:
        pd.DataFrame: ``date``, ``vector``, ``table``, ``coordinate``,
        ``title``, ``value``, ``unit``.
    """
    out = frame.copy()
    scaled = out["scalar_factor_code"].fillna(0).ne(0)
    unit = out["unit"].fillna("")
    factor = out["scalar_factor"].fillna("")
    named = pd.Series(
        [f.lower() in u.lower() for u, f in zip(unit, factor, strict=True)],
        index=out.index,
    )
    combined = (unit + " (" + factor + ")").str.replace(r"^ \(", "(", regex=True)
    out["unit"] = unit.where(~scaled | named, combined)
    return tidy_frame(out, _TIDY_DIMS)
