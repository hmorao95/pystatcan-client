"""
Module entry point enabling ``python -m pystatcan``.

Delegates to :func:`pystatcan.core.main`, the same entry point as the
``statcan`` console script.
"""

from __future__ import annotations

from pystatcan.core import main

if __name__ == "__main__":
    main()
