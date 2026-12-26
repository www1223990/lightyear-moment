"""Machine-readable external pulsar catalogue metadata and source hints.

The curated core catalogue in :mod:`lightyear_moment.anchor` contains the ten
historical reference entries (two shipped local observations plus eight
sky-ranking references).  This module adds verified *public online* entries
from the XAO Nanshan 25 m PSRFITS archive, the CTPA DR1 FAST polarization
profile archive, and the ScienceDB FAST single-pulse PSRFITS archive for
PSR J1922+3745, stored in ``data/pulsar_catalog_extra.json``.

Nothing in this module fabricates observations: the extra entries carry
published catalogue coordinates/periods and a pointer to the real public
archive that supplies observations on demand.  Their ``source_paths`` remain
empty, so they are categorised as catalogue-only for local anniversary
ranking while still being selectable for online generation.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_DATA_PATH = Path(__file__).resolve().parent / "data" / "pulsar_catalog_extra.json"

# Public online sources attached to the ten curated core entries.  The
# priority order records which archive is tried first.  Existing CSIRO-verified
# entries keep CSIRO first; Crab uses Nanshan because its smallest CSIRO raw
# file exceeds the default download budget; J2145-0750 falls back to CTPA if
# its large CSIRO raw file cannot be fetched.
_CORE_EXTERNAL_INFO: dict[str, dict[str, Any]] = {
    "J0835-4510": {"online_sources": ["csiro"]},
    "J0737-3039A": {"online_sources": ["csiro"]},
    "J1909-3744": {"online_sources": ["csiro"]},
    "J0534+2200": {
        "online_sources": ["nanshan", "csiro"],
        "nanshan_object": "0534+2200",
    },
    "J1921+2153": {
        "online_sources": ["csiro", "nanshan"],
        "nanshan_object": "1921+2153",
    },
    "J1713+0747": {
        "online_sources": ["csiro", "ctpa"],
        "ctpa_profile": "J1713+0747",
    },
    "J2145-0750": {
        "online_sources": ["csiro", "ctpa"],
        "ctpa_profile": "J2145-0750",
    },
    "J2124-3358": {"online_sources": ["csiro"]},
}


@lru_cache(maxsize=1)
def load_extra_catalog_document() -> dict[str, Any]:
    """Load and cache the static online-catalog metadata document."""
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("pulsars"), list):
        raise RuntimeError(f"invalid extra pulsar catalog metadata: {_DATA_PATH}")
    return raw


def extra_catalog_entries() -> list[dict[str, Any]]:
    """Return deep-ish copies of the extra catalogue entries."""
    return [dict(e, aliases=list(e.get("aliases") or []),
                 source_paths=list(e.get("source_paths") or []))
            for e in load_extra_catalog_document()["pulsars"]]


def online_source_metadata() -> dict[str, Any]:
    return dict(load_extra_catalog_document().get("sources") or {})


def _norm_name(value: Any) -> str:
    return str(value or "").strip().upper().replace(" ", "")


@lru_cache(maxsize=1)
def _alias_index() -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for name, info in _CORE_EXTERNAL_INFO.items():
        rec = dict(info)
        rec.setdefault("name", name)
        for key in (name, f"PSR{name}"):
            index[_norm_name(key)] = rec
    for e in extra_catalog_entries():
        rec = dict(e)
        for alias in [e.get("name"), *(e.get("aliases") or [])]:
            key = _norm_name(alias)
            if key:
                index.setdefault(key, rec)
        # Also accept a bare Nanshan object name (e.g. 0332+5434) as an alias.
        obj = e.get("nanshan_object")
        if obj:
            index.setdefault(_norm_name(obj), rec)
    return index


def source_info_for(name: str) -> dict[str, Any]:
    """Return online-source metadata for a canonical name or alias."""
    rec = _alias_index().get(_norm_name(name))
    return dict(rec) if rec else {}


def preferred_online_sources(name: str) -> list[str]:
    """Return ordered online source keys for ``name`` (empty if unknown)."""
    rec = source_info_for(name)
    srcs = rec.get("online_sources") if rec else None
    if isinstance(srcs, list):
        return [str(s).strip().lower() for s in srcs if str(s).strip()]
    # Unknown names keep the historical CSIRO-first behaviour.
    return ["csiro"]


def nanshan_object_for(name: str) -> str | None:
    rec = source_info_for(name)
    obj = rec.get("nanshan_object") if rec else None
    return str(obj).strip() if obj else None


def ctpa_profile_for(name: str) -> str | None:
    rec = source_info_for(name)
    prof = rec.get("ctpa_profile") if rec else None
    return str(prof).strip() if prof else None


def fast_dataset_for(name: str) -> dict[str, str] | None:
    """Return FAST single-pulse dataset metadata for ``name``, if registered."""
    rec = source_info_for(name)
    dataset_id = rec.get("fast_dataset_id") if rec else None
    if not dataset_id:
        return None
    return {
        "dataset_id": str(dataset_id).strip(),
        "target": str(rec.get("name") or name).strip(),
        "source": "fast",
    }


__all__ = [
    "load_extra_catalog_document",
    "extra_catalog_entries",
    "online_source_metadata",
    "source_info_for",
    "preferred_online_sources",
    "nanshan_object_for",
    "ctpa_profile_for",
    "fast_dataset_for",
]