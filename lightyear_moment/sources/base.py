"""Unified source adapter base classes and metadata structures."""
from __future__ import annotations

import hashlib
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np

MJD_UNIX_EPOCH = 40587.0
SECONDS_PER_DAY = 86400.0


class SourceError(RuntimeError):
    """Raised when a source cannot be parsed, is not raw observation data, etc."""


def mjd_to_datetime(mjd: float) -> datetime:
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=float(mjd) - MJD_UNIX_EPOCH)


def mjd_to_iso(mjd: float) -> str:
    dt = mjd_to_datetime(mjd)
    # ISO8601 UTC with millisecond precision is enough for source bookkeeping.
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def datetime_to_mjd(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() / SECONDS_PER_DAY + MJD_UNIX_EPOCH


def iso_to_mjd(value: str) -> float:
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return datetime_to_mjd(dt)


def sha256_file(path: str, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk_size), b""):
            h.update(block)
    return h.hexdigest()


@dataclass
class BlockInfo:
    """One time-contiguous block of raw samples.

    PSRFITS fold-mode: one SUBINT row (NBIN phase bins x NCHAN x NPOL).
    SIGPROC .fil: the single filterbank stream (one block).
    SigMF: one capture (or the whole dataset if captures have no sample_start).
    """
    index: int
    start_mjd: float
    end_mjd: float
    start_utc: str
    end_utc: str
    n_samples: int
    nominal_duration_seconds: float
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SourceMetadata:
    source_id: str
    adapter: str
    path: str
    sha256: str
    filesize_bytes: int
    format: str
    format_version: str
    telescope: str
    target: str
    project: str
    backend: str
    obs_mode: str
    start_mjd: float
    end_mjd: float
    start_utc: str
    end_utc: str
    duration_seconds: float
    n_blocks: int
    channels: int
    pols: int
    phase_bins: int
    samples_per_block: int
    sample_dtype: str
    byte_order: str
    payload_bytes_per_block: int
    data_column_offset_bytes: int
    blocks: list[BlockInfo] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["coverage"] = {
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "start_mjd": self.start_mjd,
            "end_mjd": self.end_mjd,
            "duration_seconds": self.duration_seconds,
        }
        d["blocks_summary"] = {
            "count": len(self.blocks),
            "first": self.blocks[0].to_dict() if self.blocks else None,
            "last": self.blocks[-1].to_dict() if self.blocks else None,
        }
        return d


@dataclass
class SourceChunk:
    """Unified chunk of raw integer samples selected from a source."""
    source_id: str
    chunk_id: int
    start_mjd: float
    end_mjd: float
    start_utc: str
    end_utc: str
    block_indices: list[int]
    block_slices: list[dict[str, Any]]
    data: np.ndarray  # flat 1-D array of raw samples in file order
    sample_dtype: str
    byte_order: str
    phase_extrapolated: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def n_raw_samples(self) -> int:
        return int(self.data.size)

    @property
    def n_raw_bytes(self) -> int:
        return int(self.data.size * self.data.dtype.itemsize)

    def summary(self) -> dict[str, Any]:
        """JSON-serialisable summary WITHOUT raw sample content."""
        return {
            "source_id": self.source_id,
            "chunk_id": self.chunk_id,
            "start_mjd": self.start_mjd,
            "end_mjd": self.end_mjd,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "block_indices": list(self.block_indices),
            "block_slices": self.block_slices,
            "n_raw_samples": self.n_raw_samples,
            "n_raw_bytes": self.n_raw_bytes,
            "sample_dtype": self.sample_dtype,
            "byte_order": self.byte_order,
            "phase_extrapolated": self.phase_extrapolated,
            "metadata": self.metadata,
        }


class SourceAdapter(ABC):
    """Base class for all raw pulsar observation adapters."""

    adapter_name = "base"
    format_label = "unknown"

    def __init__(self, path: str):
        self.path = os.fspath(path)
        if not os.path.exists(self.path):
            raise SourceError(f"source file does not exist: {self.path}")
        self.filesize_bytes = os.path.getsize(self.path)
        self._metadata: Optional[SourceMetadata] = None

    # ---- required API -----------------------------------------------------
    @classmethod
    @abstractmethod
    def can_parse(cls, path: str) -> bool:
        """Cheap header/suffix sniffing used by the source registry."""

    @abstractmethod
    def inspect(self) -> SourceMetadata:
        """Parse headers and return unified metadata (no payload loaded)."""

    @abstractmethod
    def read_block(self, index: int, start_sample: int = 0,
                   stop_sample: Optional[int] = None) -> np.ndarray:
        """Read raw samples [start_sample:stop_sample) of block ``index`` as 1-D array."""

    # ---- helpers ----------------------------------------------------------
    @property
    def metadata(self) -> SourceMetadata:
        if self._metadata is None:
            self._metadata = self.inspect()
        return self._metadata

    @property
    def blocks(self) -> list[BlockInfo]:
        return self.metadata.blocks

    @property
    def n_blocks(self) -> int:
        return self.metadata.n_blocks

    @property
    def bytes_per_sample(self) -> int:
        return int(np.dtype(self.metadata.sample_dtype).itemsize)

    def coverage(self) -> dict:
        md = self.metadata
        return {
            "start_utc": md.start_utc,
            "end_utc": md.end_utc,
            "start_mjd": md.start_mjd,
            "end_mjd": md.end_mjd,
            "duration_seconds": md.duration_seconds,
        }

    def read_all_samples(self) -> np.ndarray:
        """Convenience for small sources / tests."""
        return np.concatenate([self.read_block(i) for i in range(self.n_blocks)])