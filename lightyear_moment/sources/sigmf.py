"""SigMF (.sigmf-data + .sigmf-meta) adapter.

Uses only the standard library json module (the optional ``sigmf`` package is
not required). Supports the SigMF datatype grammar ``<c|r><f|i|u><bits>[_<le|be>]``.
For complex data, floating-point complex samples are returned as complex arrays;
complex integer samples are returned as interleaved components (I,Q,I,Q...).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

import numpy as np

from .base import (
    BlockInfo, SourceAdapter, SourceError, SourceMetadata,
    SECONDS_PER_DAY, iso_to_mjd, mjd_to_iso, sha256_file,
)

_DT_RE = re.compile(r"^([cr])([fiu])(\d+)(?:_(le|be))?$")


def _datatype_to_dtype(datatype: str):
    m = _DT_RE.match(datatype.strip())
    if not m:
        raise SourceError(f"unsupported SigMF datatype: {datatype!r}")
    shape, kind, bits, endian = m.groups()
    bits = int(bits)
    if bits not in (8, 16, 32, 64):
        raise SourceError(f"unsupported SigMF sample bit width: {bits}")
    if kind == "f" and bits not in (32, 64):
        raise SourceError(f"unsupported float bit width: {bits}")
    bo = "=" if bits == 8 else ("<" if (endian or "le") == "le" else ">")
    kind_map = {"f": "f", "i": "i", "u": "u"}
    if shape == "r":
        return np.dtype(f"{bo}{kind_map[kind]}{bits // 8}"), False, bits // 8
    # complex
    if kind == "f":
        return np.dtype(f"{bo}c{bits // 4}"), True, bits // 8 * 2
    # complex integer: expose interleaved signed components
    return np.dtype(f"{bo}{kind_map[kind]}{bits // 8}"), True, bits // 8 * 2


class SigMFSource(SourceAdapter):
    adapter_name = "sigmf"
    format_label = "SigMF"

    def __init__(self, path: str):
        meta_path = self._resolve_meta(path)
        super().__init__(meta_path)
        self._data_path = meta_path[:-len(".sigmf-meta")] + ".sigmf-data"
        self._meta: dict = {}
        self._sample_size = 1
        self._components = 1
        self._np_dtype = np.dtype("u1")
        self._block_private: list[dict] = []

    @staticmethod
    def _resolve_meta(path: str) -> str:
        p = str(path)
        if p.endswith(".sigmf-meta"):
            return p
        if p.endswith(".sigmf-data"):
            return p[:-len(".sigmf-data")] + ".sigmf-meta"
        raise SourceError(f"SigMF path must end with .sigmf-data or .sigmf-meta: {path}")

    @classmethod
    def can_parse(cls, path: str) -> bool:
        return str(path).lower().endswith((".sigmf-data", ".sigmf-meta"))

    @property
    def bytes_per_sample(self) -> int:
        return int(self._sample_size)

    def _load(self):
        if self._meta:
            return
        meta_path = self.path
        if not os.path.exists(meta_path):
            raise SourceError(f"SigMF meta file not found: {meta_path}")
        with open(meta_path, "r", encoding="utf-8") as f:
            self._meta = json.load(f)
        global_obj = self._meta.get("global", {})
        datatype = global_obj.get("datatype")
        if not datatype:
            raise SourceError("SigMF meta missing global.datatype")
        dt, is_complex, sample_size = _datatype_to_dtype(datatype)
        self._np_dtype = dt
        self._components = 2 if is_complex else 1
        self._sample_size = sample_size
        self._data_path = str(Path(meta_path[:-len(".sigmf-meta")] + ".sigmf-data"))
        if not os.path.exists(self._data_path):
            raise SourceError(f"SigMF data file not found: {self._data_path}")
        self.filesize_bytes = os.path.getsize(self._data_path)

    def inspect(self) -> SourceMetadata:
        if self._metadata is not None:
            return self._metadata
        self._load()
        g = self._meta.get("global", {})
        datatype = g.get("datatype")
        data_size = os.path.getsize(self._data_path)
        n_samples_total = data_size // self._sample_size
        sample_rate = g.get("sample_rate")
        center_freq = g.get("center_frequency")
        captures = self._meta.get("captures") or [{"sample_start": 0}]
        captures = sorted(captures, key=lambda c: int(c.get("sample_start", 0)))

        blocks: list[BlockInfo] = []
        self._block_private = []
        for i, cap in enumerate(captures):
            s0 = int(cap.get("sample_start", 0))
            s1 = int(captures[i + 1].get("sample_start", n_samples_total)) if i + 1 < len(captures) else n_samples_total
            count = max(0, s1 - s0)
            dt_str = cap.get("datetime") or g.get("datetime")
            start_mjd = iso_to_mjd(dt_str) if dt_str else None
            dur = (count / float(sample_rate)) if sample_rate else 0.0
            end_mjd = (start_mjd + dur / SECONDS_PER_DAY) if start_mjd is not None else None
            blocks.append(BlockInfo(
                index=i,
                start_mjd=start_mjd, end_mjd=end_mjd,
                start_utc=mjd_to_iso(start_mjd) if start_mjd is not None else "unknown",
                end_utc=mjd_to_iso(end_mjd) if end_mjd is not None else "unknown",
                n_samples=int(count), nominal_duration_seconds=float(dur),
                extra={"sample_start": s0, "capture_index": i, "datetime": dt_str},
            ))
            self._block_private.append({
                "sample_start": s0, "n_samples": int(count),
                "byte_offset": s0 * self._sample_size,
            })

        if blocks and blocks[0].start_mjd is not None:
            start_mjd = min(b.start_mjd for b in blocks if b.start_mjd is not None)
            end_mjd = max(b.end_mjd for b in blocks if b.end_mjd is not None)
            start_utc, end_utc = mjd_to_iso(start_mjd), mjd_to_iso(end_mjd)
            duration = (end_mjd - start_mjd) * SECONDS_PER_DAY
        else:
            start_mjd = end_mjd = None
            start_utc = end_utc = "unknown"
            duration = 0.0

        extra = {
            "meta": self._meta,
            "data_path": os.path.abspath(self._data_path),
            "datatype": datatype,
            "sample_rate_hz": sample_rate,
            "center_frequency_hz": center_freq,
            "components_per_sample": self._components,
            "bytes_per_sample": self._sample_size,
            "total_samples": int(n_samples_total),
            "annotation_count": len(self._meta.get("annotations") or []),
            "note": "SigMF meta JSON parsed with stdlib json; no sigmf package required.",
        }
        md = SourceMetadata(
            source_id=f"sigmf:{os.path.basename(self._data_path)}",
            adapter=self.adapter_name,
            path=os.path.abspath(self._data_path),
            sha256=sha256_file(self._data_path),
            filesize_bytes=data_size,
            format="SigMF (.sigmf-data + .sigmf-meta)",
            format_version="SigMF meta JSON",
            telescope=str(g.get("telescope", "unknown")),
            target=str(g.get("source_name", g.get("description", "unknown"))),
            project="unknown",
            backend=str(g.get("backend", g.get("hw", "unknown"))),
            obs_mode="BASEBAND/IQ",
            start_mjd=start_mjd if start_mjd is not None else 0.0,
            end_mjd=end_mjd if end_mjd is not None else 0.0,
            start_utc=start_utc, end_utc=end_utc,
            duration_seconds=duration,
            n_blocks=len(blocks), channels=1, pols=self._components,
            phase_bins=0, samples_per_block=int(blocks[0].n_samples) if blocks else 0,
            sample_dtype=str(self._np_dtype),
            byte_order="little-endian" if self._np_dtype.itemsize > 1 and self._np_dtype.byteorder != ">" else ("big-endian" if self._np_dtype.byteorder == ">" else "n/a"),
            payload_bytes_per_block=int(blocks[0].n_samples * self._sample_size) if blocks else 0,
            data_column_offset_bytes=0,
            blocks=blocks, extra=extra,
        )
        self._metadata = md
        return md

    def read_block(self, index: int, start_sample: int = 0,
                   stop_sample: Optional[int] = None) -> np.ndarray:
        self.inspect()
        if index < 0 or index >= len(self._block_private):
            raise IndexError(f"SigMF capture index {index} out of range")
        bp = self._block_private[index]
        n = bp["n_samples"]
        if start_sample < 0 or start_sample > n:
            raise ValueError(f"start_sample {start_sample} outside [0,{n}]")
        stop = n if stop_sample is None else min(int(stop_sample), n)
        count = stop - start_sample
        byte_off = bp["byte_offset"] + start_sample * self._sample_size
        with open(self._data_path, "rb") as f:
            f.seek(byte_off)
            raw = f.read(count * self._sample_size)
        if len(raw) != count * self._sample_size:
            raise SourceError("unexpected EOF reading SigMF data")
        # Complex floating dtypes (e.g. <c8) already carry both I/Q components;
        # interleaved integer components need an explicit factor of two.
        if np.issubdtype(self._np_dtype, np.complexfloating):
            elements = count
        else:
            elements = count * self._components
        return np.frombuffer(raw, dtype=self._np_dtype, count=elements).copy()