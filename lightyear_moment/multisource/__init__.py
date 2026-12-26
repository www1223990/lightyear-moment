"""Unified persistent-state multi-source interface (fifth-stage integration).

Sources supported through one protocol:

A (primary): NMDB_OULU, NMDB_APTY, GOES18_XRSB
B (historical real observations): PARKES_J0437_PSRFITS,
  PARKES_J1022_PSRFITS, ICECUBE_ODF_QT, ICECUBE_ODF_IC59_RUN115150,
  ICECUBE_ODF_RUN121585
C (limited availability): NMDB_NAIN, GOES19_XRSB

The verified whitening algorithm is not modified here. Output mapping uses the
existing core rejection-sampling helpers for decimal, dice (legacy default), or
inclusive integer ranges. NMDB (OULU/APTY/NAIN) and GOES (18/19 XRS-B) also
support online latest-snapshot fetching; Parkes and IceCube remain archive-only.
"""
from .sources import (
    LEGACY_WHITEN_DOMAIN, PUBLIC_REPRO_SALT, SALT_DERIVATION,
    PRIMARY_SOURCES, SOURCE_NAMES, SOURCE_SPECS, SourceSpec,
    SourceUnavailableError, SourceDataError, load_source, source_catalog,
    source_summary,
)
from .online import (
    ONLINE_SOURCE_NAMES, ONLINE_SOURCE_URLS, NMDB_REALTIME_URL, GOES_ONLINE_URLS,
    default_online_cache_dir, fetch_online_snapshot, online_source_url,
)
from .stateful import (
    MAX_COUNT, OUTPUT_FORMATS, InsufficientSourceData, OutOfOrderIngestError,
    default_state_dir, generate_from_source, ingest_source,
    load_state, preview_source_window, reset_source_state, save_state,
    state_path, state_summary,
)

__all__ = [
    "LEGACY_WHITEN_DOMAIN", "PUBLIC_REPRO_SALT", "SALT_DERIVATION",
    "PRIMARY_SOURCES", "SOURCE_NAMES", "SOURCE_SPECS", "SourceSpec",
    "SourceUnavailableError", "SourceDataError", "load_source", "source_catalog",
    "source_summary", "ONLINE_SOURCE_NAMES", "ONLINE_SOURCE_URLS",
    "NMDB_REALTIME_URL", "GOES_ONLINE_URLS", "default_online_cache_dir",
    "fetch_online_snapshot", "online_source_url",
    "MAX_COUNT", "OUTPUT_FORMATS", "InsufficientSourceData", "OutOfOrderIngestError",
    "default_state_dir", "generate_from_source", "ingest_source", "load_state",
    "preview_source_window", "reset_source_state", "save_state", "state_path",
    "state_summary",
]