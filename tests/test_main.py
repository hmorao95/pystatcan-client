"""This module tests ``python -m pystatcan``."""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For the environment passed to the subprocess
import subprocess  # For running python -m pystatcan --help  # ruff: ignore[suspicious-subprocess-import]
import sys  # For the running Python interpreter
from pathlib import Path  # For the repository root path

from pystatcan import __main__ as entry  # For the python -m entry module under test
from pystatcan import cli  # For the CLI entry point it calls

ROOT = Path(__file__).resolve().parents[1]


def test_main_module_runs_cli() -> None:
    """This function checks that python -m pystatcan runs the console-script entry point."""
    assert vars(entry)["cli"] is cli.cli


def test_python_dash_m_help() -> None:
    """This function checks that python -m pystatcan --help shows the commands and exits 0."""
    result = subprocess.run(
        [sys.executable, "-m", "pystatcan", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PAGER": "cat",
            "PYTHONPATH": str(ROOT / "src"),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        },
        timeout=120,
    )
    assert result.returncode == 0
    assert "statcan" in result.stdout + result.stderr
