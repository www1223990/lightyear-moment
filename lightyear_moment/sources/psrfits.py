"""PSRFITS (.rf / .fits) parser — pure stdlib + numpy, no astropy required.

Implements the subset needed for raw Parkes / ATNF fold-mode and search-mode files:
  * primary HDU keywords (telescope, target, MJD, mode ...)
  * SUBINT BINTABLE extensions: TFORM/TTYPE/TDIM column layout, DATA column
    offset, big-endian int16 payload, per-row TSUBINT / OFFS_SUB timing.
"""
from __future__ import annotations

import os
import struct
from typing import Any, Optional

import numpy as np

from .base import (
    BlockInfo, SourceAdapter, SourceError, SourceMetadata,
    SECONDS_PER_DAY, mjd_to_iso, sha256_file,
)

_FITS_ITEM = {
    "L": ("|b1", 1), "B": ("u1", 1), "I": (">i2", 2), "J": (">i4", 4),
    "K": (">i8", 8), "E": (">f4", 4), "D": (">f8", 8), "A": ("S1", 1),
    "C": (">c8", 8), "M": (">c16", 16),
}


def _parse_kv_card(card: str):
    """Parse one 80-char FITS header card into (key, value) or (None, None)."""
    if len(card) < 10 or card[8:10] != "= ":
        return None, None
    key = card[:8].strip()
    raw = card[10:]
    if "/" in raw:
        # comment separator; strings are quoted so '/' inside quotes is rare here
        raw = raw.split("/")[0]
    raw = raw.strip()
    if raw.startswith("'"):
        # strip surrounding quotes, un-double escaped single quotes
        end = raw.rfind("'")
        val = raw[1:end].replace("''", "'") if end > 0 else raw.strip("'")
        val = val.strip()
        return key, val
    if raw in ("T", "F"):
        return key, (raw == "T")
    try:
        if any(ch in raw for ch in (".", "E", "e", "D", "d")):
            return key, float(raw.replace("D", "E").replace("d", "e"))
        return key, int(raw)
    except ValueError:
        return key, raw


def _read_header(fh, offset: int):
    """Read a FITS header starting at byte offset; returns (cards, kv, next_offset)."""
    cards: list[str] = []
    off = offset
    while True:
        fh.seek(off)
        blk = fh.read(2880)
        if len(blk) < 2880:
            raise SourceError(f"truncated FITS header at offset {off}")
        off += 2880
        for i in range(0, 2880, 80):
            cards.append(blk[i:i + 80].decode("latin1"))
        if any(c[:8].strip() == "END" for c in cards[-36:]):
            break
    kv: dict[str, Any] = {}
    for c in cards:
        k, v = _parse_kv_card(c)
        if k is not None:
            kv[k] = v
    return cards, kv, off


def _tform_parse(tform: str):
    s = tform.strip()
    if not s:
        raise SourceError("empty TFORM")
    code = s[-1].upper()
    repeat = int(s[:-1]) if len(s) > 1 else 1
    if code not in _FITS_ITEM:
        raise SourceError(f"unsupported FITS BINTABLE TFORM code: {tform!r}")
    dtype, item = _FITS_ITEM[code]
    return code, repeat, dtype, item * repeat


def _parse_tdim(raw: str) -> Optional[list[int]]:
    if not raw:
        return None
    s = str(raw).strip().strip("'()")
    try:
        return [int(x.strip()) for x in s.split(",") if x.strip()]
    except ValueError:
        return None


class PSRFITSSource(SourceAdapter):
    adapter_name = "psrfits"
    format_label = "PSRFITS"

    def __init__(self, path: str):
        super().__init__(path)
        self._blocks_private: list[dict[str, Any]] = []
        self._header_info: dict[str, Any] = {}

    # ------------------------------------------------------------------ sniff
    @classmethod
    def can_parse(cls, path: str) -> bool:
        try:
            with open(path, "rb") as f:
                head = f.read(80 * 6)
            return b"SIMPLE" in head and (path.lower().endswith((".rf", ".fits", ".fit", ".fz")) or b"FITS" in head)
        except OSError:
            return False

    # ---------------------------------------------------------------- inspect
    def inspect(self) -> SourceMetadata:
        if self._metadata is not None:
            return self._metadata
        fh = open(self.path, "rb")
        try:
            _, kv0, off = _read_header(fh, 0)
            fitstype = str(kv0.get("FITSTYPE", "")).strip()
            if "PSRFITS" not in fitstype.upper():
                raise SourceError(
                    f"not a PSRFITS file (FITSTYPE={fitstype!r}): {self.path}")
            if str(kv0.get("OBS_MODE", "")).strip().upper() == "CAL":
                # CAL files are still raw observations, but flag it in metadata.
                pass

            blocks_private: list[dict[str, Any]] = []
            subint_ext_info: list[dict[str, Any]] = []
            ext_idx = 0
            while off < self.filesize_bytes:
                cards, kv, hdr_end = _read_header(fh, off)
                if int(kv.get("NAXIS", 0)) == 0:
                    off = hdr_end
                    ext_idx += 1
                    continue
                naxis = int(kv.get("NAXIS", 0))
                if naxis != 2 or str(kv.get("XTENSION", "")).strip() != "BINTABLE":
                    # skip non-table HDU
                    n1 = int(kv.get("NAXIS1", 0)); n2 = int(kv.get("NAXIS2", 0))
                    dbytes = n1 * n2 + int(kv.get("PCOUNT", 0))
                    off = hdr_end + ((dbytes + 2879) // 2880) * 2880
                    ext_idx += 1
                    continue

                naxis1 = int(kv["NAXIS1"]); naxis2 = int(kv["NAXIS2"])
                pcount = int(kv.get("PCOUNT", 0))
                data_bytes = naxis1 * naxis2 + pcount
                next_off = hdr_end + ((data_bytes + 2879) // 2880) * 2880
                extname = str(kv.get("EXTNAME", "")).strip()

                if extname == "SUBINT":
                    nfields = int(kv["TFIELDS"])
                    data_col_index = None
                    tform: dict[int, str] = {}
                    ttype: dict[int, str] = {}
                    tdim: dict[int, str] = {}
                    for i in range(1, nfields + 1):
                        tform[i] = str(kv.get(f"TFORM{i}", "")).strip()
                        ttype[i] = str(kv.get(f"TTYPE{i}", "")).strip()
                        if f"TDIM{i}" in kv:
                            tdim[i] = str(kv[f"TDIM{i}"])
                    col_off: dict[str, int] = {}
                    col_size: dict[str, int] = {}
                    col_code: dict[str, str] = {}
                    col_repeat: dict[str, int] = {}
                    cur = 0
                    for i in range(1, nfields + 1):
                        code, repeat, dtype, nbytes = _tform_parse(tform[i])
                        name = ttype[i]
                        col_off[name] = cur
                        col_size[name] = nbytes
                        col_code[name] = code
                        col_repeat[name] = repeat
                        if name == "DATA":
                            data_col_index = i
                        cur += nbytes
                    if cur != naxis1:
                        raise SourceError(
                            f"SUBINT column sizes sum {cur} != NAXIS1 {naxis1}")
                    if "DATA" not in col_off:
                        raise SourceError("SUBINT extension has no DATA column")
                    data_code = col_code["DATA"]
                    data_repeat = col_repeat["DATA"]
                    data_dtype = _FITS_ITEM[data_code][0]
                    data_item = _FITS_ITEM[data_code][1]
                    data_col_offset = col_off["DATA"]
                    if data_repeat * data_item != col_size["DATA"]:
                        raise SourceError("DATA TFORM size mismatch")

                    npol = int(kv.get("NPOL", 0)) or 1
                    nchan = int(kv.get("NCHAN", 0)) or 1
                    nbin = int(kv.get("NBIN", 0)) or 1
                    tdim_data_raw = tdim.get(data_col_index) if data_col_index is not None else None
                    dims = _parse_tdim(tdim_data_raw or "")
                    if dims:
                        # FITS TDIM lists fastest-varying dimension first.
                        shape = list(reversed(dims))
                        if int(np.prod(shape)) != data_repeat:
                            raise SourceError(
                                f"TDIM {dims} product != DATA elements {data_repeat}")
                    else:
                        if npol * nchan * nbin != data_repeat:
                            raise SourceError(
                                f"NPOL*NCHAN*NBIN != DATA elements {data_repeat}")
                        shape = [npol, nchan, nbin]

                    # timing reference of observation
                    stt_imjd = float(kv0.get("STT_IMJD", 0))
                    stt_smjd = float(kv0.get("STT_SMJD", 0))
                    stt_offs = float(kv0.get("STT_OFFS", 0.0))
                    stt_mjd = stt_imjd + (stt_smjd + stt_offs) / SECONDS_PER_DAY

                    # columns we care about for timing per row
                    need_cols = [c for c in ("INDEXVAL", "TSUBINT", "OFFS_SUB", "PERIOD")
                                 if c in col_off]
                    header_col_bytes = max(
                        (col_off[c] + col_size[c] for c in need_cols), default=0)
                    header_col_bytes = max(header_col_bytes, 0)

                    fh.seek(hdr_end)
                    row_header_block = fh.read(header_col_bytes)
                    for r in range(naxis2):
                        if r > 0:
                            fh.seek(hdr_end + r * naxis1)
                            row_header_block = fh.read(header_col_bytes)
                        vals: dict[str, float] = {}
                        for c in need_cols:
                            code = col_code[c]
                            if code == "D":
                                vals[c] = struct.unpack_from(">d", row_header_block, col_off[c])[0]
                            elif code == "E":
                                vals[c] = struct.unpack_from(">f", row_header_block, col_off[c])[0]
                            elif code == "J":
                                vals[c] = float(struct.unpack_from(">i", row_header_block, col_off[c])[0])
                            else:
                                vals[c] = 0.0
                        tsubint = float(vals.get("TSUBINT", 0.0))
                        offs_sub = float(vals.get("OFFS_SUB", 0.0))
                        center_mjd = stt_mjd + offs_sub / SECONDS_PER_DAY
                        start_mjd = center_mjd - 0.5 * tsubint / SECONDS_PER_DAY
                        end_mjd = center_mjd + 0.5 * tsubint / SECONDS_PER_DAY
                        block_index = len(blocks_private)
                        blocks_private.append({
                            "index": block_index,
                            "start_mjd": start_mjd, "end_mjd": end_mjd,
                            "start_utc": mjd_to_iso(start_mjd),
                            "end_utc": mjd_to_iso(end_mjd),
                            "n_samples": int(np.prod(shape)),
                            "nominal_duration_seconds": tsubint,
                            "subint_row": r,
                            "subint_ext_index": len(subint_ext_info),
                            "tsubint_seconds": tsubint,
                            "offs_sub_seconds": offs_sub,
                            "center_mjd": center_mjd,
                            "data_abs_offset": int(hdr_end + r * naxis1 + data_col_offset),
                            "row_stride_bytes": naxis1,
                            "shape": shape,
                            "dtype": data_dtype,
                            "itemsize": data_item,
                            "n_elements": data_repeat,
                            "header_offset": off,
                            "header_end_offset": hdr_end,
                        })

                    subint_ext_info.append({
                        "ext_index": ext_idx,
                        "header_offset": off,
                        "header_end_offset": hdr_end,
                        "naxis1_bytes": naxis1,
                        "naxis2_rows": naxis2,
                        "data_column_offset_bytes": data_col_offset,
                        "data_tform": tform[data_col_index] if data_col_index else None,
                        "tdim": tdim_data_raw,
                        "array_shape": shape,
                        "dtype": data_dtype,
                        "byte_order": "big-endian",
                        "int_type": kv.get("INT_TYPE"),
                        "epochs": kv.get("EPOCHS"),
                    })
                off = next_off
                ext_idx += 1
        finally:
            fh.close()

        if not blocks_private:
            raise SourceError(f"no SUBINT extensions found in {self.path}")

        blocks = [BlockInfo(**{k: b[k] for k in (
            "index", "start_mjd", "end_mjd", "start_utc", "end_utc",
            "n_samples", "nominal_duration_seconds")},
            extra={k: b[k] for k in (
                "tsubint_seconds", "offs_sub_seconds", "center_mjd", "shape",
                "dtype", "itemsize", "subint_row", "subint_ext_index")})
            for b in blocks_private]

        starts = [b["start_mjd"] for b in blocks_private]
        ends = [b["end_mjd"] for b in blocks_private]
        start_mjd, end_mjd = min(starts), max(ends)
        shp = blocks_private[0]["shape"]
        npol, nchan, nbin = (shp[0], shp[1], shp[2]) if len(shp) == 3 else (int(kv0.get("NPOL", 1)), int(kv0.get("NCHAN", 1)), int(shp[-1]))
        first = blocks_private[0]
        source_id = f"psrfits:{str(kv0.get('SRC_NAME', 'unknown')).strip()}:{str(kv0.get('DATE-OBS', '')).strip()}"

        extra = {
            "primary_header": {k: kv0.get(k) for k in (
                "FITSTYPE", "HDRVER", "DATE", "DATE-OBS", "TELESCOP", "PROJID",
                "BACKEND", "FRONTEND", "SRC_NAME", "OBS_MODE", "OBSFREQ",
                "OBSBW", "OBSNCHAN", "STT_IMJD", "STT_SMJD", "STT_OFFS",
                "RA", "DEC", "IBEAM") if k in kv0},
            "subint_extensions": subint_ext_info,
            "n_subint_extensions": len(subint_ext_info),
            "data_column_offset_bytes_per_ext": [e["data_column_offset_bytes"] for e in subint_ext_info],
            "naxis1_bytes": first["row_stride_bytes"],
            "payload_bytes_per_block": first["n_elements"] * first["itemsize"],
            "block_layout_note": "Each SUBINT row = fixed header columns + DATA column; rows are strided by NAXIS1.",
        }

        md = SourceMetadata(
            source_id=source_id,
            adapter=self.adapter_name,
            path=os.path.abspath(self.path),
            sha256=sha256_file(self.path),
            filesize_bytes=self.filesize_bytes,
            format="PSRFITS (FITS binary table, SUBINT extension)",
            format_version=str(kv0.get("HDRVER", "unknown")).strip(),
            telescope=str(kv0.get("TELESCOP", "unknown")).strip(),
            target=str(kv0.get("SRC_NAME", "unknown")).strip(),
            project=str(kv0.get("PROJID", "unknown")).strip(),
            backend=str(kv0.get("BACKEND", "unknown")).strip(),
            obs_mode=str(kv0.get("OBS_MODE", "unknown")).strip(),
            start_mjd=start_mjd, end_mjd=end_mjd,
            start_utc=mjd_to_iso(start_mjd), end_utc=mjd_to_iso(end_mjd),
            duration_seconds=(end_mjd - start_mjd) * SECONDS_PER_DAY,
            n_blocks=len(blocks),
            channels=nchan, pols=npol, phase_bins=nbin,
            samples_per_block=first["n_elements"],
            sample_dtype=first["dtype"],
            byte_order="big-endian",
            payload_bytes_per_block=first["n_elements"] * first["itemsize"],
            data_column_offset_bytes=subint_ext_info[0]["data_column_offset_bytes"],
            blocks=blocks,
            extra=extra,
        )
        self._metadata = md
        self._blocks_private = blocks_private
        self._header_info = extra["primary_header"]
        return md

    # ------------------------------------------------------------- read block
    def read_block(self, index: int, start_sample: int = 0,
                   stop_sample: Optional[int] = None) -> np.ndarray:
        if not self._blocks_private:
            self.inspect()
        if index < 0 or index >= len(self._blocks_private):
            raise IndexError(f"block index {index} out of range 0..{len(self._blocks_private)-1}")
        b = self._blocks_private[index]
        n = int(b["n_elements"])
        if start_sample < 0 or start_sample > n:
            raise ValueError(f"start_sample {start_sample} outside [0,{n}]")
        stop = n if stop_sample is None else min(int(stop_sample), n)
        if stop < start_sample:
            raise ValueError("stop_sample < start_sample")
        count = stop - start_sample
        itemsize = int(b["itemsize"])
        with open(self.path, "rb") as fh:
            fh.seek(int(b["data_abs_offset"]) + start_sample * itemsize)
            raw = fh.read(count * itemsize)
        if len(raw) != count * itemsize:
            raise SourceError("unexpected EOF while reading PSRFITS DATA column")
        arr = np.frombuffer(raw, dtype=np.dtype(b["dtype"]), count=count)
        # convert big-endian to native numeric dtype (values unchanged)
        native = arr.astype(np.dtype(b["dtype"]).newbyteorder("="), copy=True)
        return native