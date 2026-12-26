"""This module checks and normalises the arguments: vectors, product ids and table numbers, coordinates and period counts. No HTTP."""

from __future__ import annotations  # For postponed evaluation of annotations

import numbers  # For refusing coordinates given as numbers with decimals
import re  # For reading vector, table and coordinate spellings
from collections.abc import Iterable  # For accepting iterable arguments
from typing import TYPE_CHECKING, Any  # For type-only imports and untyped batches

if TYPE_CHECKING:
    from collections.abc import Sequence  # For the batch type hint

    # polars is an optional extra, imported lazily at runtime (as_polars).

# Number of dimensions in a coordinate: shorter ones are padded with zeros.
_COORDINATE_LENGTH = 10


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #
# Separators between several values given as one string.
_SEPARATORS = re.compile(r"[,;\s]+")


def _split(values: object) -> list[object]:
    """
    This function turns one value, a separated string or an iterable into a flat list.

    Args:
        values (object): ``"v1, v2"``, ``"v1;v2"``, ``123``, or an iterable
            of those.

    Returns:
        list[object]: The single values, empty strings dropped.
    """
    if isinstance(values, str):
        return [v for v in _SEPARATORS.split(values.strip()) if v]
    if isinstance(values, Iterable):
        out: list[object] = []
        for value in values:
            out.extend(_split(value))
        return out
    return [values]


def _vector_id(value: object) -> int:
    """
    This function reads a vector as its number.

    Args:
        value (object): ``"v41690973"``, ``"V41690973"``, ``"41690973"`` or
            ``41690973``.

    Returns:
        int: The vector number.

    Raises:
        ValueError: If the value is not a vector.
    """
    text = str(value).strip()
    match = re.fullmatch(r"[vV]?(\d{1,12})", text)
    if isinstance(value, bool) or match is None or int(match.group(1)) == 0:
        msg = f"Not a vector: {value!r} (expected e.g. 'v41690973' or 41690973)."
        raise ValueError(msg)
    return int(match.group(1))


def _vector_ids(vectors: object) -> list[int]:
    """
    This function reads one or several vectors, dropping repeats but keeping the order.

    Args:
        vectors (object): A vector, a separated string or an iterable.

    Returns:
        list[int]: The vector numbers.

    Raises:
        ValueError: If no vector is given or one is not a vector.
    """
    ids = list(dict.fromkeys(_vector_id(v) for v in _split(vectors)))
    if not ids:
        msg = "No vector given."
        raise ValueError(msg)
    return ids


def _product_id(table: object) -> int:
    """
    This function reads a table as its eight-digit product id.

    The table number as printed on the website, ``18-10-0004-01``, ends with a
    two-digit view number that the WDS does not use; it is dropped.

    Args:
        table (object): ``18100004``, ``"18-10-0004-01"``, ``"1810000401"`` or
            ``"18100004"``.

    Returns:
        int: The product id.

    Raises:
        ValueError: If the value is not a table number.
    """
    digits = re.sub(r"[\s-]", "", str(table))
    eight, ten = 8, 10
    if (
        isinstance(table, bool)
        or not digits.isdigit()
        or len(digits) not in {eight, ten}
    ):
        msg = f"Not a table number: {table!r} (expected e.g. 18100004 or '18-10-0004-01')."
        raise ValueError(msg)
    return int(digits[:eight])


def table_number(product_id: object) -> str:
    """
    This function spells a product id as the table number printed on the website.

    Args:
        product_id (object): A table, in any spelling :func:`_product_id`
            reads.

    Returns:
        str: For example ``"18-10-0004-01"`` for ``18100004``.
    """
    text = f"{_product_id(product_id):08d}"
    return f"{text[:2]}-{text[2:4]}-{text[4:]}-01"


def _coordinate(value: object) -> str:
    """
    This function spells a coordinate with all ten positions.

    Args:
        value (object): Member ids joined by dots, as text such as ``"2.2"``;
            missing trailing positions are zeros. A single member id may be a
            whole number.

    Returns:
        str: The coordinate, such as ``"2.2.0.0.0.0.0.0.0.0"``.

    Raises:
        ValueError: If it is not a dotted list of at most ten member ids, or
            is a number with decimals: as a number ``2.10`` is ``2.1``, which
            names another series.
    """
    if isinstance(value, numbers.Real) and not isinstance(value, numbers.Integral):
        msg = (
            f"Coordinate {value!r} is a number, which does not tell 2.1 from 2.10 "
            "(two series): give coordinates as text, such as '2.10', and read a "
            "file that holds them with dtype=str."
        )
        raise ValueError(msg)  # ruff: ignore[type-check-without-type-error] - like every bad argument here
    parts = str(value).strip().split(".")
    if not all(p.isdigit() for p in parts) or len(parts) > _COORDINATE_LENGTH:
        msg = f"Not a coordinate: {value!r} (expected member ids joined by dots, e.g. '2.2')."
        raise ValueError(msg)
    parts += ["0"] * (_COORDINATE_LENGTH - len(parts))
    return ".".join(str(int(p)) for p in parts)


def _coordinates(values: object) -> list[str]:
    """
    This function reads one or several coordinates, dropping repeats but keeping the order.

    Args:
        values (object): A coordinate as text, a string of several separated
            by commas, semicolons or spaces, or an iterable of those.

    Returns:
        list[str]: The coordinates with all ten positions.

    Raises:
        ValueError: If no coordinate is given.
    """
    coords = list(dict.fromkeys(_coordinate(v) for v in _split(values)))
    if not coords:
        msg = "No coordinate given."
        raise ValueError(msg)
    return coords


def _periods(value: int) -> int:
    """
    This function checks a number of latest periods.

    Args:
        value (int): The number of periods.

    Returns:
        int: The same number.

    Raises:
        ValueError: If it is not a positive whole number.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"periods must be a positive whole number, got {value!r}."
        raise ValueError(msg)
    return value


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    """
    This function splits a list into consecutive batches.

    Args:
        items (Sequence[Any]): The list.
        size (int): The batch size.

    Returns:
        list[Sequence[Any]]: The batches.
    """
    return [items[i : i + size] for i in range(0, len(items), size)]
