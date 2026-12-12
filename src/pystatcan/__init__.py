"""
Public package interface for :mod:`pystatcan`.

A typed wrapper for the Statistics Canada Web Data Service (WDS). The
implementation lives in the modules of this package (:mod:`pystatcan.client`,
:mod:`pystatcan.cli`, ...); the names most callers need are re-exported here,
so ``from pystatcan import StatCan`` is enough.

Exports:
    StatCan: The client.
    StatCanError: An error answer from the WDS.
    ReleaseWindowError: HTTP 409, the daily release window (00:00 to 08:30
        Eastern time).
    TableUnavailableError: A table being published (status 6) or not
        available (status 7).
    WDS_LIMIT: The request limit the client enforces (25 requests a second).
    VECTORS_PER_REQUEST: Vectors or coordinates sent in one request.
    BASE_URL: Root of the WDS.
    table_number: Spell a product id as a table number (``18-10-0004-01``).
    main: Entry point of the ``statcan`` command line.
"""

from __future__ import annotations

from pystatcan.cli import main
from pystatcan.client import BASE_URL, VECTORS_PER_REQUEST, WDS_LIMIT, StatCan
from pystatcan.exceptions import ReleaseWindowError, StatCanError, TableUnavailableError
from pystatcan.selection import table_number

#: The package version (kept equal to pyproject.toml and CITATION.cff).
__version__ = "0.2.0"

__all__ = [
    "BASE_URL",
    "VECTORS_PER_REQUEST",
    "WDS_LIMIT",
    "ReleaseWindowError",
    "StatCan",
    "StatCanError",
    "TableUnavailableError",
    "main",
    "table_number",
]
