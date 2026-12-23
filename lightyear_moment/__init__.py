"""光年一瞬 / Lightyear Moment.

First-hand raw pulsar observation data -> physical entropy purification ->
SHA-256/HKDF whitening -> unbiased rejection sampling -> decimal / dice /
arbitrary-range / time-anchored anniversary digits.

Version 1.0.0 consolidates stages 0-3 into the ``lightyear_moment`` package.
The legacy package name ``pulsar_entropy`` is kept as a compatibility alias.
"""
from __future__ import annotations

__version__ = "1.0.0"
__project_name__ = "光年一瞬"
__english_name__ = "lightyear-moment"

from .config import DEFAULT_OUTPUT_DIGITS, PROJECT_ROOT  # noqa: F401

__all__ = [
    "__version__",
    "__project_name__",
    "__english_name__",
    "PROJECT_ROOT",
    "DEFAULT_OUTPUT_DIGITS",
]