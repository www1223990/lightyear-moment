"""IceCube Open Data Format (ODF) parser, ported from the official odf_tools.

Reference: https://icecube.umd.edu/PublicData/data/odf_tools.tgz
Original code in ``tools/odf_tools/odf-tarball/python/`` is Python 2 era.
No byte layout or numeric encoding was changed here.  The official code
defines:

* 4-byte unsigned integers: big-endian
* 8-byte unsigned longs: big-endian
* 8-byte "float": a custom sign(1) + biased exponent(11) + decimal-scaled
  mantissa(52) encoding, NOT IEEE-754 binary64.  The decoder is::

      sign = -1 if bit63 else +1
      exp = bits[62:52]          # biased by 1023
      mant = bits[51:0]
      value = sign * (mant / 1e15) * 2**(exp - 1023)

This module only reads events / geometry; it does not modify ODF files.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterator, Optional
import gzip
import struct
import time

_HEADER_PREFIX = struct.Struct(">IIQ")       # runID, year, startTime
_U32 = struct.Struct(">I")
_U64 = struct.Struct(">Q")


class ODFError(RuntimeError):
    """Raised when an ODF stream is truncated or structurally invalid."""


def decode_odf_float(raw8: bytes) -> float:
    """Decode one official 8-byte ODF float exactly as odf_tools/encoder.py."""
    if len(raw8) != 8:
        raise ODFError(f"ODF float must be 8 bytes, got {len(raw8)}")
    bits = int.from_bytes(raw8, "big")
    sign = -1.0 if (bits >> 63) else 1.0
    exponent = (bits >> 52) & 0x7FF
    mantissa = bits & ((1 << 52) - 1)
    return sign * (mantissa / 1e15) * (2.0 ** (exponent - 1023))


def decode_odf_float_bits(bits: int) -> float:
    """Same as decode_odf_float for an already-unpacked big-endian uint64."""
    sign = -1.0 if (bits >> 63) else 1.0
    exponent = (bits >> 52) & 0x7FF
    mantissa = bits & ((1 << 52) - 1)
    return sign * (mantissa / 1e15) * (2.0 ** (exponent - 1023))


def event_time_utc(year: int, start_time_ticks: int) -> datetime:
    """Convert (year, tenths-of-ns since Jan 1) to a UTC datetime.

    Official event_time.py uses microsecond resolution by truncating the
    remaining 1e-10 s ticks.  We keep microseconds for ISO output and also
    retain the original tick count separately for exact ordering/time spans.
    """
    if year < 1970 or year > 2200:
        raise ODFError(f"implausible ODF year: {year}")
    microsec = start_time_ticks // 10000
    return datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=microsec)


@dataclass
class ODFEvent:
    run_id: int
    year: int
    start_time_ticks: int
    event_length: float
    triggers: list[tuple[float, str]]
    hits: list[tuple[float, float, float, float, float]]
    hit_raw_q_t: bytes
    source_offset: int
    source_index: int

    @property
    def start_utc(self) -> datetime:
        return event_time_utc(self.year, self.start_time_ticks)


class _ByteReader:
    """Small buffered exact reader; tracks absolute file offset."""

    def __init__(self, fh: BinaryIO):
        self.fh = fh
        self.offset = 0

    def read(self, n: int) -> bytes:
        b = self.fh.read(n)
        if len(b) != n:
            raise ODFError(
                f"truncated ODF at offset {self.offset}: wanted {n} bytes, got {len(b)}")
        self.offset += n
        return b

    def read_zero_is_eof(self, n: int) -> Optional[bytes]:
        b = self.fh.read(n)
        if not b:
            return None
        if len(b) != n:
            raise ODFError(
                f"truncated ODF at offset {self.offset}: wanted {n} bytes, got {len(b)}")
        self.offset += n
        return b


def open_odf(path: str | Path) -> BinaryIO:
    p = Path(path)
    if p.suffix == ".gz":
        return gzip.open(p, "rb")
    return open(p, "rb")


def read_event(reader: _ByteReader, source_index: int = 0) -> Optional[ODFEvent]:
    offset = reader.offset
    head = reader.read_zero_is_eof(16)
    if head is None:
        return None
    run_id, year, start_time = _HEADER_PREFIX.unpack(head)
    raw_event_length = reader.read(8)
    event_length = decode_odf_float(raw_event_length)
    ntriggers = _U64.unpack(reader.read(8))[0]
    if ntriggers > 1_000_000:
        raise ODFError(f"implausible trigger count {ntriggers} at offset {offset}")
    triggers: list[tuple[float, str]] = []
    for _ in range(ntriggers):
        ttime = decode_odf_float(reader.read(8))
        nchar = _U32.unpack(reader.read(4))[0]
        if nchar > 4096:
            raise ODFError(f"implausible trigger-name length {nchar} at offset {reader.offset}")
        name = reader.read(nchar).decode("ascii", errors="replace")
        triggers.append((ttime, name))
    nhits = _U64.unpack(reader.read(8))[0]
    if nhits > 10_000_000:
        raise ODFError(f"implausible hit count {nhits} at offset {reader.offset}")
    blob = reader.read(nhits * 40)
    hits: list[tuple[float, float, float, float, float]] = []
    raw_qt = bytearray(nhits * 16)
    view = memoryview(blob)
    for i in range(nhits):
        base = i * 40
        q_bits, t_bits, x_bits, y_bits, z_bits = struct.unpack_from(">5Q", blob, base)
        # store the original 8-byte q and 8-byte t fields losslessly
        raw_qt[i * 16:(i * 16) + 8] = view[base:base + 8]
        raw_qt[(i * 16) + 8:(i * 16) + 16] = view[base + 8:base + 16]
        hits.append((
            decode_odf_float_bits(q_bits),
            decode_odf_float_bits(t_bits),
            decode_odf_float_bits(x_bits),
            decode_odf_float_bits(y_bits),
            decode_odf_float_bits(z_bits),
        ))
    return ODFEvent(
        run_id=run_id,
        year=year,
        start_time_ticks=start_time,
        event_length=event_length,
        triggers=triggers,
        hits=hits,
        hit_raw_q_t=bytes(raw_qt),
        source_offset=offset,
        source_index=source_index,
    )


def iter_events(path: str | Path) -> Iterator[ODFEvent]:
    """Yield all events from an ODF or .odf.gz file in file order."""
    with open_odf(path) as fh:
        reader = _ByteReader(fh)
        idx = 0
        while True:
            ev = read_event(reader, source_index=idx)
            if ev is None:
                return
            yield ev
            idx += 1


def read_geometry(path: str | Path) -> dict[tuple[int, int], tuple[float, float, float]]:
    """Parse geometry.odf: repeated (uint32 string, uint32 om, 3 ODF floats)."""
    geo: dict[tuple[int, int], tuple[float, float, float]] = {}
    with open_odf(path) as fh:
        reader = _ByteReader(fh)
        while True:
            head = reader.read_zero_is_eof(8)
            if head is None:
                return geo
            string_id, om_id = struct.unpack(">II", head)
            x = decode_odf_float(reader.read(8))
            y = decode_odf_float(reader.read(8))
            z = decode_odf_float(reader.read(8))
            geo[(string_id, om_id)] = (x, y, z)


def quick_probe(path: str | Path, n_events: int = 3) -> dict:
    """Return a small JSON-friendly summary for format/provenance checks."""
    t0 = time.time()
    events = []
    with open_odf(path) as fh:
        reader = _ByteReader(fh)
        for i in range(n_events):
            ev = read_event(reader, source_index=i)
            if ev is None:
                break
            events.append({
                "run_id": ev.run_id,
                "year": ev.year,
                "start_time_ticks": ev.start_time_ticks,
                "start_utc": ev.start_utc.isoformat().replace("+00:00", "Z"),
                "event_length": ev.event_length,
                "n_triggers": len(ev.triggers),
                "trigger_names": [t[1] for t in ev.triggers],
                "n_hits": len(ev.hits),
                "first_hits_q_t_xyz": [list(h) for h in ev.hits[:3]],
            })
    return {
        "file": str(path),
        "first_events": events,
        "elapsed_sec": round(time.time() - t0, 3),
    }


__all__ = [
    "ODFError", "ODFEvent", "decode_odf_float", "decode_odf_float_bits",
    "event_time_utc", "iter_events", "open_odf", "read_geometry", "quick_probe",
]