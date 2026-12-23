"""Unified source adapter registry."""
from __future__ import annotations

from .base import (
    BlockInfo, SourceAdapter, SourceChunk, SourceError, SourceMetadata,
    mjd_to_datetime, mjd_to_iso, iso_to_mjd, datetime_to_mjd, sha256_file,
)
from .psrfits import PSRFITSSource
from .fil import FILSource
from .sigmf import SigMFSource

_ADAPTERS = (PSRFITSSource, FILSource, SigMFSource)


def detect_adapter_class(path: str):
    """Sniff file content / suffix and return a matching adapter class."""
    for cls in _ADAPTERS:
        try:
            if cls.can_parse(path):
                return cls
        except Exception:
            continue
    raise SourceError(
        f"unrecognised source file (expected PSRFITS .rf/.fits, SIGPROC .fil or SigMF .sigmf-data/.sigmf-meta): {path}")


def open_source(path: str) -> SourceAdapter:
    """Open a raw pulsar observation file with the appropriate adapter."""
    cls = detect_adapter_class(path)
    return cls(path)


__all__ = [
    "BlockInfo", "SourceAdapter", "SourceChunk", "SourceError", "SourceMetadata",
    "PSRFITSSource", "FILSource", "SigMFSource", "detect_adapter_class", "open_source",
    "mjd_to_datetime", "mjd_to_iso", "iso_to_mjd", "datetime_to_mjd", "sha256_file",
]