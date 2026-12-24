"""Minimal IceCube Open Data Format (ODF) reader for raw DOM q/t payloads.

Ported from the official IceCube ``odf_tools`` layout (see
``icecube_random/tools/odf_tools/PORTING_NOTES.md`` and the IceCube public
data documentation).  The byte layout and numeric encoding are unchanged:

* 4-byte/8-byte unsigned integers are big-endian;
* an ODF "float" is a custom 8-byte sign/exponent/mantissa encoding, decoded as
  ``sign * (mantissa / 1e15) * 2**(exponent - 1023)``.

Only the raw 8-byte ``q`` and 8-byte ``t`` fields of each hit are retained for
entropy-input construction.  Geometry, trigger names, run identifiers and event
indices remain framing/provenance metadata and are never fed to the whitener as
physical entropy.
"""
from __future__ import annotations

import gzip
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

_U32 = struct.Struct(">I")
_U64 = struct.Struct(">Q")


class ODFError(RuntimeError):
    """Raised when an ODF stream is truncated or structurally invalid."""


def decode_odf_float(raw8: bytes) -> float:
    """Decode one official 8-byte ODF float exactly as odf_tools/encoder.py."""
    if len(raw8) != 8:
        raise ODFError(f"ODF float must be 8 bytes, got {len(raw8)}")
    return decode_odf_float_bits(int.from_bytes(raw8, "big"))


def decode_odf_float_bits(bits: int) -> float:
    sign = -1.0 if (bits >> 63) else 1.0
    exponent = (bits >> 52) & 0x7FF
    mantissa = bits & ((1 << 52) - 1)
    return sign * (mantissa / 1e15) * (2.0 ** (exponent - 1023))


def event_time_utc(year: int, start_time_ticks: int) -> datetime:
    """Convert (year, tenths-of-ns since Jan 1) to UTC datetime."""
    if year < 1970 or year > 2200:
        raise ODFError(f"implausible ODF year: {year}")
    microsec = int(start_time_ticks) // 10000
    return datetime(int(year), 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=microsec)


@dataclass(frozen=True)
class ODFEventQT:
    """One ODF event with raw q/t hit payload and real event timing."""

    run_id: int
    year: int
    start_time_ticks: int
    event_length: float
    triggers: tuple[tuple[float, str], ...]
    n_hits: int
    raw_qt: bytes
    source_offset: int
    source_index: int

    @property
    def start_utc(self) -> datetime:
        return event_time_utc(self.year, self.start_time_ticks)


class _ByteReader:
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
    if p.suffix.lower() == ".gz":
        return gzip.open(p, "rb")
    return open(p, "rb")


def read_event_qt(reader: _ByteReader, source_index: int = 0) -> Optional[ODFEventQT]:
    offset = reader.offset
    head = reader.read_zero_is_eof(16)
    if head is None:
        return None
    run_id, year, start_time = struct.unpack(">IIQ", head)
    event_length = decode_odf_float(reader.read(8))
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
    n_hits = _U64.unpack(reader.read(8))[0]
    if n_hits > 10_000_000:
        raise ODFError(f"implausible hit count {n_hits} at offset {reader.offset}")
    blob = reader.read(n_hits * 40)
    raw_qt = bytearray(n_hits * 16)
    view = memoryview(blob)
    for i in range(n_hits):
        base = i * 40
        raw_qt[i * 16:(i * 16) + 16] = view[base:base + 16]
    return ODFEventQT(
        run_id=run_id,
        year=year,
        start_time_ticks=start_time,
        event_length=event_length,
        triggers=tuple(triggers),
        n_hits=n_hits,
        raw_qt=bytes(raw_qt),
        source_offset=offset,
        source_index=source_index,
    )


def iter_event_qt(path: str | Path, max_events: Optional[int] = None) -> Iterator[ODFEventQT]:
    """Yield events in file order, optionally stopping after ``max_events``."""
    limit = None if max_events is None else int(max_events)
    if limit is not None and limit <= 0:
        return
    with open_odf(path) as fh:
        reader = _ByteReader(fh)
        idx = 0
        while limit is None or idx < limit:
            ev = read_event_qt(reader, source_index=idx)
            if ev is None:
                return
            yield ev
            idx += 1


__all__ = [
    "ODFError", "ODFEventQT", "decode_odf_float", "decode_odf_float_bits",
    "event_time_utc", "iter_event_qt", "open_odf", "read_event_qt",
]