"""This module tests the package interface: exports and versions."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For reading pyproject.toml, CITATION.cff and the README

import pytest  # For approx

import pystatcan  # For the package version and exports
from pystatcan import cli, client  # For the CLI and client modules


def test_version_matches_citation() -> None:
    """This function checks that pyproject.toml, CITATION.cff, the README and ``__version__`` agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme
    assert pystatcan.__version__ == version


def test_exports() -> None:
    """This function checks that the package exports the same names as before the move to modules."""
    assert sorted(pystatcan.__all__) == [
        "BASE_URL",
        "ReleaseWindowError",
        "StatCan",
        "StatCanError",
        "TableUnavailableError",
        "VECTORS_PER_REQUEST",
        "WDS_LIMIT",
        "main",
        "table_number",
    ]
    assert pystatcan.main is cli.cli


def test_reexports() -> None:
    """This function checks that the package re-exports the client and its request limit."""
    assert pystatcan.StatCan is client.StatCan
    assert pystatcan.WDS_LIMIT.requests_per_second == pytest.approx(25.0)
    assert "user-guide" in pystatcan.WDS_LIMIT.source
