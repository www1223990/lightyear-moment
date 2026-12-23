"""Legacy compatibility shim for ``pulsar_entropy`` -> ``lightyear_moment``.

Importing this package exposes the canonical :mod:`lightyear_moment` API under
the historical ``pulsar_entropy`` name.  See ``python -m pulsar_entropy``.
"""
from __future__ import annotations

from lightyear_moment import *  # noqa: F401,F403
from lightyear_moment import (
    __english_name__,
    __project_name__,
    __version__,
    DEFAULT_OUTPUT_DIGITS,
    PROJECT_ROOT,
)
from lightyear_moment.compat_pulsar_entropy import register_legacy_aliases

register_legacy_aliases(__name__)

__all__ = [
    "__version__",
    "__project_name__",
    "__english_name__",
    "PROJECT_ROOT",
    "DEFAULT_OUTPUT_DIGITS",
]