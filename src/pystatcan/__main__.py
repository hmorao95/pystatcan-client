"""
Run the command-line interface as ``python -m pystatcan``.

The ``statcan`` console script runs the same :func:`pystatcan.cli.cli`.
"""

from pystatcan.cli import cli

if __name__ == "__main__":
    cli()
