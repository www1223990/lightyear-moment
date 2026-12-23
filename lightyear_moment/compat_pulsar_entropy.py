"""Compatibility helpers for the legacy ``pulsar_entropy`` package name.

The canonical package is :mod:`lightyear_moment`.  This module can install a
complete in-memory alias so that existing imports such as::

    import pulsar_entropy
    from pulsar_entropy.core.purify import purify_payload
    from pulsar_entropy.config import PROJECT_ROOT

resolve to the corresponding ``lightyear_moment`` modules without duplicating
source code.
"""
from __future__ import annotations

import importlib
import sys

CANONICAL_PACKAGE = "lightyear_moment"
LEGACY_PACKAGE = "pulsar_entropy"

# Submodules exposed through the legacy namespace.
_SUBMODULES = (
    "config",
    "cli",
    "pipeline",
    "anchor",
    "final_summary",
    "compat_pulsar_entropy",
    "core",
    "core.purify",
    "core.whiten",
    "core.map_digits",
    "sources",
    "sources.base",
    "sources.psrfits",
    "sources.fil",
    "sources.sigmf",
    "sources.merge",
    "timeaxis",
    "timeaxis.slicer",
    "validators",
    "validators.decimal_validator",
)


def register_legacy_aliases(alias: str = LEGACY_PACKAGE) -> None:
    """Register ``alias`` and all submodules as aliases of lightyear_moment."""
    canonical = importlib.import_module(CANONICAL_PACKAGE)
    sys.modules[alias] = canonical
    for sub in _SUBMODULES:
        mod = importlib.import_module(f"{CANONICAL_PACKAGE}.{sub}")
        sys.modules[f"{alias}.{sub}"] = mod
        if "." not in sub:
            setattr(canonical, sub, mod)


def legacy_main(argv: list[str] | None = None) -> int:
    """Run the canonical CLI through the legacy compatibility entry point."""
    from .cli import main

    return int(main(argv))