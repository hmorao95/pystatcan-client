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
            "table": f"{int(obj['productId']):08d}",
            "coordinate": obj.get("coordinate"),
            "ref_per": point.get("refPer"),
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
