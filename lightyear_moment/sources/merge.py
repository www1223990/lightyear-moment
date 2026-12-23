"""Multi-source entropy fusion with per-block provenance.

Fusion modes:
  * ``sequential``  - concatenate purified byte streams in source order;
  * ``interleave``  - round-robin fixed-size blocks from every source;
  * ``hash_mix``    - domain-separated SHA-256 per round over one block from
                      every source: SHA256(domain || round || len||source_id ||
                      source_sha256 || offset || chunk ...), producing 32 bytes
                      per round while retaining a full contributor mapping.

No fusion function silently substitutes one source for another or reuses bytes:
if a source cannot supply its required blocks, ``FusionError`` is raised.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from ..config import DEFAULT_MERGE_BLOCK_BYTES, MERGE_HASH_MIX_DOMAIN


class FusionError(ValueError):
    """Raised when the fused stream cannot be produced from the supplied sources."""


@dataclass
class SourceEntropy:
    """Purified entropy bytes from one sliced real source (bytes never logged)."""
    entry_id: str
    path: str
    source_id: str
    source_file_sha256: str
    target: str
    telescope: str
    slice_start_utc: str
    slice_end_utc: str
    slice_start_mjd: float
    slice_end_mjd: float
    block_indices: list[int]
    phase_extrapolated: bool
    time_end_approximate: bool
    raw_bytes: bytes = field(repr=False)
    purify_stats: dict[str, Any] = field(default_factory=dict)

    @property
    def n_bytes(self) -> int:
        return len(self.raw_bytes)

    def slice_window(self) -> dict:
        return {
            "start_utc": self.slice_start_utc,
            "end_utc": self.slice_end_utc,
            "start_mjd": self.slice_start_mjd,
            "end_mjd": self.slice_end_mjd,
            "block_indices": list(self.block_indices),
            "phase_extrapolated": bool(self.phase_extrapolated),
            "time_end_approximate": bool(self.time_end_approximate),
        }


@dataclass
class MergedEntropy:
    mode: str
    block_size: int
    fused_bytes: bytes = field(repr=False)
    mapping: list[dict[str, Any]]
    source_usage: list[dict[str, Any]]
    summary: dict[str, Any]


def _provenance_header(se: SourceEntropy) -> dict[str, Any]:
    return {
        "source_entry_id": se.entry_id,
        "source_id": se.source_id,
        "source_file_sha256": se.source_file_sha256,
        "source_target": se.target,
        "slice_start_utc": se.slice_start_utc,
        "slice_end_utc": se.slice_end_utc,
        "source_block_indices": list(se.block_indices),
        "phase_extrapolated": bool(se.phase_extrapolated),
        "time_end_approximate": bool(se.time_end_approximate),
    }


def _usage_from_mapping(sources: list[SourceEntropy], mapping: list[dict],
                        mode: str) -> list[dict]:
    usage = {
        se.entry_id: {
            "source_entry_id": se.entry_id,
            "path": se.path,
            "source_id": se.source_id,
            "source_file_sha256": se.source_file_sha256,
            "source_target": se.target,
            **se.slice_window(),
            "purified_bytes_available": se.n_bytes,
            "bytes_used_in_fused_stream": 0,
            "fused_byte_ranges": [],
            "blocks_used": 0,
            "used": False,
        }
        for se in sources
    }
    for m in mapping:
        if mode == "hash_mix":
            for c in m.get("contributors", []):
                u = usage[c["source_entry_id"]]
                start, end = int(c["source_cleaned_byte_start"]), int(c["source_cleaned_byte_end"])
                used = end - start
                u["bytes_used_in_fused_stream"] += used
                u["blocks_used"] += 1
                rng = [int(m["fused_byte_start"]), int(m["fused_byte_end"])]
                if not u["fused_byte_ranges"] or rng[0] > u["fused_byte_ranges"][-1][1]:
                    u["fused_byte_ranges"].append(rng)
                else:
                    u["fused_byte_ranges"][-1][1] = max(u["fused_byte_ranges"][-1][1], rng[1])
        else:
            u = usage[m["source_entry_id"]]
            used = int(m["fused_byte_end"]) - int(m["fused_byte_start"])
            u["bytes_used_in_fused_stream"] += used
            u["blocks_used"] += 1
            rng = [int(m["fused_byte_start"]), int(m["fused_byte_end"])]
            if not u["fused_byte_ranges"] or rng[0] > u["fused_byte_ranges"][-1][1]:
                u["fused_byte_ranges"].append(rng)
            else:
                u["fused_byte_ranges"][-1][1] = max(u["fused_byte_ranges"][-1][1], rng[1])
    out = []
    for se in sources:
        u = usage[se.entry_id]
        u["used"] = bool(u["bytes_used_in_fused_stream"] > 0)
        out.append(u)
    return out


def merge_entropy(sources: list[SourceEntropy], *, mode: str = "sequential",
                  min_merged_bytes: int,
                  block_size: int = DEFAULT_MERGE_BLOCK_BYTES) -> MergedEntropy:
    """Fuse purified source bytes according to ``mode``.

    ``min_merged_bytes`` is the minimum length of the fused byte stream the
    caller needs (the whitener consumes exactly this many bytes).  Every fused
    block is recorded in ``mapping`` with source id / file SHA-256 / sliced UTC
    window / source and fused byte offsets.
    """
    if not sources:
        raise FusionError("at least one source is required for fusion")
    if mode not in ("sequential", "interleave", "hash_mix"):
        raise FusionError(f"unknown merge mode: {mode!r}")
    if min_merged_bytes <= 0:
        raise FusionError("min_merged_bytes must be positive")
    if block_size <= 0:
        raise FusionError("block_size must be positive")
    for se in sources:
        if se.n_bytes <= 0:
            raise FusionError(f"source {se.source_id} has zero purified bytes")

    mapping: list[dict[str, Any]] = []
    out = bytearray()

    if mode == "sequential":
        for se in sources:
            pos = 0
            while pos < se.n_bytes and len(out) < min_merged_bytes:
                take = min(block_size, se.n_bytes - pos, min_merged_bytes - len(out))
                if take <= 0:
                    break
                start_f = len(out)
                out.extend(se.raw_bytes[pos:pos + take])
                entry = {
                    "fused_byte_start": start_f,
                    "fused_byte_end": len(out),
                    "fused_block_index": len(mapping),
                    "source_cleaned_byte_start": pos,
                    "source_cleaned_byte_end": pos + take,
                    "domain_label": "sequential",
                    **_provenance_header(se),
                }
                mapping.append(entry)
                pos += take
            if len(out) >= min_merged_bytes:
                break
        if len(out) < min_merged_bytes:
            raise FusionError(
                f"sequential fusion insufficient: need {min_merged_bytes} bytes, "
                f"all sources together provide {len(out)} purified bytes")

    elif mode == "interleave":
        positions = {se.entry_id: 0 for se in sources}
        idx = 0
        exhausted = set()
        while len(out) < min_merged_bytes:
            progressed = False
            for se in sources:
                if len(out) >= min_merged_bytes:
                    break
                pos = positions[se.entry_id]
                if pos >= se.n_bytes:
                    exhausted.add(se.entry_id)
                    continue
                take = min(block_size, se.n_bytes - pos, min_merged_bytes - len(out))
                if take <= 0:
                    continue
                start_f = len(out)
                out.extend(se.raw_bytes[pos:pos + take])
                mapping.append({
                    "fused_byte_start": start_f,
                    "fused_byte_end": len(out),
                    "fused_block_index": len(mapping),
                    "source_cleaned_byte_start": pos,
                    "source_cleaned_byte_end": pos + take,
                    "domain_label": "interleave",
                    **_provenance_header(se),
                })
                positions[se.entry_id] = pos + take
                progressed = True
            idx += 1
            if not progressed:
                break
        if len(out) < min_merged_bytes:
            avail = ", ".join(f"{se.source_id}: {positions[se.entry_id]}/{se.n_bytes} B"
                              for se in sources)
            raise FusionError(
                f"interleave fusion insufficient: need {min_merged_bytes} bytes, got {len(out)} "
                f"before all sources were exhausted ({avail})")

    else:  # hash_mix
        blocks_needed = (min_merged_bytes + 31) // 32
        need_per_source = blocks_needed * block_size
        short = [se for se in sources if se.n_bytes < need_per_source]
        if short:
            detail = ", ".join(f"{se.source_id}: has {se.n_bytes} B, needs {need_per_source} B"
                               for se in short)
            raise FusionError(
                f"hash_mix requires {blocks_needed} blocks x {block_size} B from EVERY source; {detail}")
        domain_label = MERGE_HASH_MIX_DOMAIN.decode("ascii")
        for r in range(blocks_needed):
            h = hashlib.sha256()
            h.update(MERGE_HASH_MIX_DOMAIN)
            h.update(struct.pack(">Q", r))
            contributors = []
            for se in sources:
                start = r * block_size
                end = start + block_size
                chunk = se.raw_bytes[start:end]
                sid = se.source_id.encode("utf-8")
                h.update(struct.pack(">H", len(sid)))
                h.update(sid)
                h.update(bytes.fromhex(se.source_file_sha256))
                h.update(struct.pack(">Q", start))
                h.update(chunk)
                contributors.append({
                    "source_cleaned_byte_start": start,
                    "source_cleaned_byte_end": end,
                    **_provenance_header(se),
                })
            digest = h.digest()
            fused_start = len(out)
            out.extend(digest)
            mapping.append({
                "fused_byte_start": fused_start,
                "fused_byte_end": fused_start + 32,
                "fused_block_index": r,
                "mix_round": r,
                "domain_label": domain_label,
                "contributors": contributors,
            })
        del out[min_merged_bytes:]

    fused = bytes(out)
    usage = _usage_from_mapping(sources, mapping, mode)
    summary = {
        "mode": mode,
        "block_size_bytes": int(block_size),
        "min_merged_bytes_required": int(min_merged_bytes),
        "fused_bytes_length": len(fused),
        "provenance_block_count": len(mapping),
        "source_usage": usage,
        "all_sources_used": bool(all(u["used"] for u in usage)),
        "hash_mix_domain_label": MERGE_HASH_MIX_DOMAIN.decode("ascii") if mode == "hash_mix" else None,
        "hash_mix_formula": (
            "SHA256(domain || round_be64 || [len(source_id)_be16 || source_id || "
            "source_file_sha256_bytes || source_byte_offset_be64 || 64B_chunk] for each source)"
            if mode == "hash_mix" else None),
        "provenance_note": (
            "Every fused block records source_id, source file SHA-256, actual sliced UTC window / "
            "block indices and source/fused byte offsets. Raw bytes are never included in reports."),
    }
    return MergedEntropy(mode=mode, block_size=block_size, fused_bytes=fused,
                         mapping=mapping, source_usage=usage, summary=summary)


__all__ = ["FusionError", "SourceEntropy", "MergedEntropy", "merge_entropy"]
