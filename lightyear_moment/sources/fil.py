"""SIGPROC filterbank (.fil) adapter — header parser + basic payload reader.

Stage-1 scope: recognises standard SIGPROC ``HEADER_START ... HEADER_END``
headers, extracts timing/frequency metadata, and reads 8/16/32-bit payloads.
Packed 1/2/4-bit filterbank payloads are recognised in the header but decoding
is intentionally left to a later stage (clear NotImplementedError).
"""
from __future__ import annotations

import os
import re
from typing import Optional

import numpy as np

from .base import (
    BlockInfo, SourceAdapter, SourceError, SourceMetadata,
    SECONDS_PER_DAY, mjd_to_iso, sha256_file,
)

_TELESCOPES = {
    1: "Arecibo", 4: "VLA", 6: "Parkes", 8: "GBT", 20: "FAST",
    21: "Lovell", 67: "Effelsberg",
}


class FILSource(SourceAdapter):
    adapter_name = "fil"
    format_label = "SIGPROC filterbank (.fil)"

    def __init__(self, path: str):
        super().__init__(path)
        self._data_offset = 0
        self._header: dict[str, str] = {}
        self._n_samples_scalar = 0
        self._sample_size = 1
        self._np_dtype = np.dtype("u1")

    @classmethod
    def can_parse(cls, path: str) -> bool:
        try:
            with open(path, "rb") as f:
                return f.read(64).startswith(b"HEADER_START")
        except OSError:
            return False

    def _parse_header(self):
        if self._header:
            return
        if not self.can_parse(self.path):
            raise SourceError(f"not a SIGPROC .fil file (missing HEADER_START): {self.path}")
        buf = bytearray()
        with open(self.path, "rb") as f:
            while b"HEADER_END" not in buf and len(buf) < 4 * 1024 * 1024:
                chunk = f.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
        idx = buf.find(b"HEADER_END")
        if idx < 0:
            raise SourceError("HEADER_END not found in .fil header")
        text = bytes(buf[:idx]).decode("latin1", errors="replace")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines or lines[0] != "HEADER_START":
            raise SourceError(".fil header must start with HEADER_START")
        header: dict[str, str] = {}
        for ln in lines[1:]:
            if "=" in ln:
                k, v = ln.split("=", 1)
                header[k.strip()] = v.strip()
        data_off = idx + len(b"HEADER_END")
        raw = bytes(buf)
        while data_off < len(raw) and raw[data_off:data_off + 1] in (b"\r", b"\n"):
            data_off += 1
        self._header = header
        self._data_offset = data_off

    def inspect(self) -> SourceMetadata:
        if self._metadata is not None:
            return self._metadata
        self._parse_header()
        h = self._header
        for req in ("nchans", "nbits", "tstart", "tsamp"):
            if req not in h:
                raise SourceError(f".fil header missing required key {req!r}")
        nchans = int(float(h["nchans"]))
        nbits = int(float(h["nbits"]))
        nifs = int(float(h.get("nifs", 1)))
        tstart = float(h["tstart"])
        tsamp_us = float(h["tsamp"])
        source_name = h.get("source_name", "unknown")

        if nbits not in (8, 16, 32):
            raise NotImplementedError(
                f".fil header recognised (nbits={nbits}) but packed 1/2/4-bit payload "
                "decoding is not implemented in stage 1")

        dtype_map = {8: np.dtype("u1"), 16: np.dtype("<i2"), 32: np.dtype("<f4")}
        dt = dtype_map[nbits]
        itemsize = dt.itemsize
        data_bytes = self.filesize_bytes - self._data_offset
        scalar_samples = data_bytes // itemsize
        n_time = scalar_samples // max(1, nifs * nchans)
        duration = n_time * tsamp_us * 1e-6
        end_mjd = tstart + duration / SECONDS_PER_DAY

        tel_id = h.get("telescope_id")
        try:
            telescope = _TELESCOPES.get(int(tel_id), f"telescope_id={tel_id}")
        except (TypeError, ValueError):
            telescope = "unknown"

        block = BlockInfo(
            index=0, start_mjd=tstart, end_mjd=end_mjd,
            start_utc=mjd_to_iso(tstart), end_utc=mjd_to_iso(end_mjd),
            n_samples=int(scalar_samples), nominal_duration_seconds=duration,
            extra={"nchans": nchans, "nifs": nifs, "nbits": nbits,
                   "tsamp_microseconds": tsamp_us},
        )
        extra = {
            "header": dict(h),
            "data_offset_bytes": self._data_offset,
            "nbits": nbits, "nchans": nchans, "nifs": nifs,
            "tsamp_microseconds": tsamp_us,
            "fch1_mhz": h.get("fch1"), "foff_mhz": h.get("foff"),
            "src_raj": h.get("src_raj"), "src_dej": h.get("src_dej"),
            "payload_layout_note": "logical samples are scalar filterbank values (nchans per time step); raw file order preserved",
        }
        md = SourceMetadata(
            source_id=f"fil:{source_name}:{h.get('tstart', '')}",
            adapter=self.adapter_name,
            path=os.path.abspath(self.path),
            sha256=sha256_file(self.path),
            filesize_bytes=self.filesize_bytes,
            format="SIGPROC filterbank (.fil)",
            format_version=str(h.get("rawdatafile", "unknown")) if h.get("rawdatafile") else "SIGPROC",
            telescope=telescope, target=source_name,
            project="unknown (SIGPROC header has no project field)",
            backend="filterbank",
            obs_mode="SEARCH/FILTERBANK",
            start_mjd=tstart, end_mjd=end_mjd,
            start_utc=mjd_to_iso(tstart), end_utc=mjd_to_iso(end_mjd),
            duration_seconds=duration,
            n_blocks=1, channels=nchans, pols=nifs,
            phase_bins=0, samples_per_block=int(scalar_samples),
            sample_dtype=str(dt), byte_order="little-endian" if nbits > 8 else "n/a",
            payload_bytes_per_block=int(scalar_samples * itemsize),
            data_column_offset_bytes=self._data_offset,
            blocks=[block], extra=extra,
        )
        self._metadata = md
        self._n_samples_scalar = int(scalar_samples)
        self._sample_size = itemsize
        self._np_dtype = dt
        return md

    def read_block(self, index: int, start_sample: int = 0,
                   stop_sample: Optional[int] = None) -> np.ndarray:
        md = self.inspect()
        if index != 0:
            raise IndexError("FIL source has a single block (index 0)")
        n = self._n_samples_scalar
        if start_sample < 0 or start_sample > n:
            raise ValueError(f"start_sample {start_sample} outside [0,{n}]")
        stop = n if stop_sample is None else min(int(stop_sample), n)
        if stop < start_sample:
            raise ValueError("stop_sample < start_sample")
        count = stop - start_sample
        with open(self.path, "rb") as f:
            f.seek(self._data_offset + start_sample * self._sample_size)
            raw = f.read(count * self._sample_size)
        if len(raw) != count * self._sample_size:
            raise SourceError("unexpected EOF while reading .fil payload")
        return np.frombuffer(raw, dtype=self._np_dtype, count=count).astype(self._np_dtype, copy=True)