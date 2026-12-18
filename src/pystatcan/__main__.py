"""
This module runs the command-line interface as ``python -m pystatcan``.

The ``statcan`` console script runs the same :func:`pystatcan.cli.cli`.
"""

from pystatcan.cli import cli  # For the console script that python -m runs

if __name__ == "__main__":
    cli()
