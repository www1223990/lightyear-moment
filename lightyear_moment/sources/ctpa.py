"""Adapter for CTPA Data Release I integrated polarization profiles (.npz).

CTPA DR1 (Chinese Pulsar Timing Array; FAST observations of 56 millisecond
pulsars, 2019-06..2022-09; NADC r103117 / r103116) publishes frequency-collapsed,
time-integrated polarization profiles as NumPy ``.npz`` files.  Each file
contains five 1-D arrays of 2048 phase bins: ``I``, ``L``, ``V``, ``psi`` and
``psi_err``.

Honesty note: these are *processed* integrated profiles, not raw PSRFITS
time-series/sub-integrations.  They have no wall-clock time axis, so this
adapter exposes each array as a phase-bin block with unknown timestamps and
marks the metadata accordingly.  The sample dtype is the published float64;
purification scales robustly before int16 quantisation.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path
from typing import Optional

import numpy as np

from .base import (
    BlockInfo, SourceAdapter, SourceError, SourceMetadata, sha256_file,
)

PROFILE_ARRAYS = ("I", "L", "V", "psi", "psi_err")


class CTPAProfileSource(SourceAdapter):
    adapter_name = "ctpa"
    format_label = "CTPA DR1 integrated polarization profile (.npz)"

    def __init__(self, path: str):
        super().__init__(path)
        self._arrays: dict[str, np.ndarray] = {}
        self._array_order: list[str] = []

    @classmethod
    def can_parse(cls, path: str) -> bool:
        p = str(path)
        if not p.lower().endswith(".npz"):
            return False
        if not os.path.isfile(p):
            return False
        try:
            with zipfile.ZipFile(p, "r") as zf:
                names = set(zf.namelist())
                return all(f"{key}.npy" in names for key in ("I", "L", "V", "psi", "psi_err"))
        except Exception:
            return False

    def _load(self) -> None:
        if self._arrays:
            return
        try:
            with np.load(self.path, allow_pickle=False) as data:
                missing = [k for k in PROFILE_ARRAYS if k not in data.files]
                if missing:
                    raise SourceError(
                        f"CTPA profile npz missing required arrays {missing}: {self.path}")
                loaded: dict[str, np.ndarray] = {}
                for key in PROFILE_ARRAYS:
                    arr = np.asarray(data[key], dtype=np.float64)
                    if arr.ndim != 1 or arr.size < 2:
                        raise SourceError(
                            f"CTPA profile array {key!r} must be 1-D with >=2 phase bins; "
                            f"got shape {arr.shape} in {self.path}")
                    if not np.all(np.isfinite(arr)):
                        raise SourceError(
                            f"CTPA profile array {key!r} contains non-finite values in {self.path}")
                    loaded[key] = arr.copy()
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"failed to read CTPA profile npz {self.path}: {exc}") from exc
        lengths = {int(v.size) for v in loaded.values()}
        if len(lengths) != 1:
            raise SourceError(
                f"CTPA profile arrays have inconsistent lengths {sorted(lengths)} in {self.path}")
        self._arrays = loaded
        self._array_order = list(PROFILE_ARRAYS)

    @staticmethod
    def _target_from_filename(path: str) -> str:
        base = Path(path).name
        upper = base.upper()
        marker = "_CPTADR1_POLPROF"
        if marker in upper:
            return base[:upper.index(marker)]
        if base.lower().endswith(".npz"):
            return base[:-4]
        return base

    def inspect(self) -> SourceMetadata:
        if self._metadata is not None:
            return self._metadata
        self._load()
        n_bins = int(self._arrays["I"].size)
        blocks: list[BlockInfo] = []
        for idx, key in enumerate(self._array_order):
            arr = self._arrays[key]
            blocks.append(BlockInfo(
                index=idx,
                start_mjd=None,  # no wall-clock time axis in integrated profile
                end_mjd=None,
                start_utc="unknown",
                end_utc="unknown",
                n_samples=int(arr.size),
                nominal_duration_seconds=0.0,
                extra={"profile_array": key, "phase_bins": int(arr.size)},
            ))
        md = SourceMetadata(
            source_id=f"ctpa:{os.path.basename(self.path)}",
            adapter=self.adapter_name,
            path=os.path.abspath(self.path),
            sha256=sha256_file(self.path),
            filesize_bytes=self.filesize_bytes,
            format=self.format_label,
            format_version="CTPA DR1 npz schema (I,L,V,psi,psi_err)",
            telescope="FAST",
            target=self._target_from_filename(self.path),
            project="CPTA Data Release I (NADC r103117 / r103116)",
            backend="FAST polarimetry (frequency-collapsed processed profile)",
            obs_mode="PSR integrated polarization profile (processed; not raw time series)",
            start_mjd=0.0,
            end_mjd=0.0,
            start_utc="unknown",
            end_utc="unknown",
            duration_seconds=0.0,
            n_blocks=len(blocks),
            channels=1,
            pols=1,
            phase_bins=n_bins,
            samples_per_block=n_bins,
            sample_dtype="float64",
            byte_order="little-endian",
            payload_bytes_per_block=n_bins * 8,
            data_column_offset_bytes=0,
            blocks=blocks,
            extra={
                "data_level": "processed integrated polarization profile (NOT raw time series)",
                "has_time_axis": False,
                "profile_arrays": list(self._array_order),
                "array_shapes": {k: list(v.shape) for k, v in self._arrays.items()},
                "array_units_note": "I,L,V Stokes profiles and polarization-position-angle psi/psi_err from CTPA DR1 publication",
                "phase_bins": n_bins,
                "no_time_axis_note": (
                    "CTPA DR1 profiles are integrated over the observing campaign; no per-sample UTC/MJD "
                    "time axis is published with the product."),
            },
        )
        self._metadata = md
        return md

    def read_block(self, index: int, start_sample: int = 0,
                   stop_sample: Optional[int] = None) -> np.ndarray:
        self._load()
        if index < 0 or index >= len(self._array_order):
            raise IndexError(f"CTPA profile block index {index} out of range")
        arr = self._arrays[self._array_order[index]]
        start = int(start_sample)
        stop = int(arr.size if stop_sample is None else min(int(stop_sample), arr.size))
        if start < 0 or start > arr.size or stop < start:
            raise ValueError(
                f"sample slice [{start}:{stop}] outside CTPA array of length {arr.size}")
        return arr[start:stop].copy()


__all__ = ["CTPAProfileSource", "PROFILE_ARRAYS"]