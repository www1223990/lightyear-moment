"""Generate dice (1..6) from real IceCube DOM photo-electron q,t records.

Integration strategy: keep the existing pulsar generator's cryptographic core
unchanged and replace ONLY the physical input preparation layer:

  1. Read real IceCube ODF events (official format parser).
  2. For each event, preserve event boundaries with explicit fixed framing and
     write each hit's original 8-byte q + 8-byte t fields (16 bytes/hit).
     DOM coordinates x/y/z, run IDs, event IDs, trigger names and hit counts
     are NOT treated as physical entropy; the small event frame header/marker
     is framing metadata only.
  3. Feed the framed byte stream into the existing
     pulsar_entropy.core.whiten.sha256_counter_whiten_v2 (direct_extract mode).
  4. Feed whitened bytes into the existing map_digits.generate_dice rejection
     sampler (b < 252 accepted, die = b % 6 + 1).

No outlier removal, AI denoising, resampling, artificial randomness, or
filtering of the detected hits is applied.  Same input file + same algorithm
gives the same output because this experiment deliberately passes a fixed
public reproducibility salt (see report); no claim of fresh entropy on reruns.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CHAT_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "code"))
if str(CHAT_ROOT) not in sys.path:
    sys.path.insert(0, str(CHAT_ROOT))

from odf_parser import iter_events  # noqa: E402
from pulsar_entropy.config import STAGE2_WHITEN_DOMAIN  # noqa: E402
from pulsar_entropy.core.map_digits import format_values, generate_dice  # noqa: E402
from pulsar_entropy.core.whiten import sha256_counter_whiten_v2  # noqa: E402
from pulsar_entropy.pipeline import _required_whitened_bytes  # noqa: E402

FRAME_START = b"\x00ICECUBE_ODF_EVENT_V1\x00"   # 22 bytes fixed marker
FRAME_END = b"\x00END_ICECUBE_ODF_EVENT_V1\x00"  # 27 bytes fixed marker
FRAME_LEN = struct.Struct(">Q")                 # 8 bytes: hit count (metadata)
DEFAULT_SOURCE = ROOT / "raw" / "LargeNChSample_122252.odf.gz"

# Public, fixed reproducibility constant (not a secret).  Existing pulsar
# pipeline uses os.urandom(32) per run; here we fix it so reruns on the same
# ODF file give identical outputs and are easy to audit.  The value is never
# claimed to add physical entropy.
SALT_DERIVATION = "SHA-256('icecube-random-experiment:v1:reproducible-salt')"
PUBLIC_REPRO_SALT = hashlib.sha256(b"icecube-random-experiment:v1:reproducible-salt").digest()


def build_stream_from_odf(source: Path, min_bytes: int) -> dict[str, Any]:
    """Read event prefixes until framed stream length >= min_bytes.

    Returns the framed bytes plus exact byte-offset map back to events/hits.
    """
    stream = bytearray()
    hit_spans: list[tuple[int, int, int, int]] = []   # start, end, event_idx, hit_idx
    event_frames: list[tuple[int, int, int, int]] = []  # start, end, event_idx, nhits
    events_yielded = 0
    events_total_seen = 0
    for ev in iter_events(source):
        events_total_seen += 1
        f_start = len(stream)
        stream.extend(FRAME_START)
        stream.extend(FRAME_LEN.pack(len(ev.hits)))
        raw = ev.hit_raw_q_t
        for j in range(len(ev.hits)):
            hs = len(stream)
            stream.extend(raw[j * 16:(j + 1) * 16])
            he = len(stream)
            hit_spans.append((hs, he, ev.source_index, j))
        stream.extend(FRAME_END)
        f_end = len(stream)
        event_frames.append((f_start, f_end, ev.source_index, len(ev.hits)))
        events_yielded += 1
        if len(stream) >= min_bytes:
            break
    if len(stream) < min_bytes:
        raise RuntimeError(
            f"Insufficient IceCube stream: need {min_bytes} bytes, got {len(stream)} "
            f"from {events_yielded} events in {source}")
    return {
        "stream": bytes(stream),
        "hit_spans": hit_spans,
        "event_frames": event_frames,
        "events_yielded": events_yielded,
        "events_scanned": events_total_seen,
    }


def generate_dice_from_odf(source: Path, n_symbols: int,
                           source_label: str | None = None) -> dict[str, Any]:
    budget = _required_whitened_bytes(n_symbols, 1, 6)
    needed_raw = int(budget["merged_raw_bytes_needed"])
    built = build_stream_from_odf(source, needed_raw)
    stream = built["stream"]
    prefix = stream[:needed_raw]

    whitened, w_info = sha256_counter_whiten_v2(
        prefix,
        int(budget["whiten_output_bytes"]),
        salt=PUBLIC_REPRO_SALT,
        domain_sep=STAGE2_WHITEN_DOMAIN,
    )
    mapped = generate_dice(whitened, None, take_from_index=1, take_count=n_symbols)
    values = [int(v) for v in mapped["values"]]
    text = format_values(values, fmt="dice", layout="continuous")

    spans = built["hit_spans"]
    hits_touched = [s for s in spans if s[0] < needed_raw]
    hits_fully = [s for s in spans if s[1] <= needed_raw]
    events_touched = [e for e in built["event_frames"] if e[0] < needed_raw]
    events_fully = [e for e in built["event_frames"] if e[1] <= needed_raw]
    q_t_bytes_in_prefix = sum(max(0, min(s[1], needed_raw) - s[0]) for s in hits_touched)
    framing_bytes_in_prefix = needed_raw - q_t_bytes_in_prefix

    # Event boundaries present in the consumed prefix, and the last event's hit count
    event_hit_counts_touched = [e[3] for e in events_touched]
    report = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_label": source_label or source.name,
        "source_file": str(source.relative_to(ROOT)) if source.is_relative_to(ROOT) else str(source),
        "source_size_bytes": source.stat().st_size,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "format": "dice",
        "range": [1, 6],
        "n_symbols": n_symbols,
        "budget": budget,
        "input_construction": {
            "description": (
                "Concatenated per-event frames: FRAME_START + uint64_be(n_hits) + "
                "n_hits * (raw_odf_q_8bytes || raw_odf_t_8bytes) + FRAME_END, in original "
                "ODF file/event/hit order."),
            "frame_start_hex": FRAME_START.hex(),
            "frame_end_hex": FRAME_END.hex(),
            "frame_len_field": "uint64 big-endian hit count (framing metadata, not entropy)",
            "hit_payload_bytes": 16,
            "hit_payload_fields": ["raw 8-byte ODF q", "raw 8-byte ODF t"],
            "fields_not_used_as_entropy": ["x", "y", "z", "runID", "year", "event index", "trigger info"],
            "modifications_to_signal": "none (no filtering, outlier removal, smoothing, or subsampling)",
            "event_boundaries_preserved": True,
            "boundary_note": (
                "Event frames never treat t as one continuous waveform across events; each event's "
                "t values remain relative to that event and explicit framing bytes separate events."),
            "stream_bytes_built": len(stream),
            "raw_bytes_consumed_by_whitening": needed_raw,
            "input_prefix_sha256": hashlib.sha256(prefix).hexdigest(),
        },
        "data_used": {
            "raw_bytes_consumed_by_whitening": needed_raw,
            "events_touched": len(events_touched),
            "events_fully_consumed": len(events_fully),
            "events_hit_counts_touched": event_hit_counts_touched,
            "dom_hits_touched": len(hits_touched),
            "dom_hits_fully_consumed": len(hits_fully),
            "partial_final_hit": len(hits_touched) > len(hits_fully),
            "physical_q_t_bytes_in_consumed_prefix": q_t_bytes_in_prefix,
            "framing_bytes_in_consumed_prefix": framing_bytes_in_prefix,
            "physical_entropy_source_bytes": q_t_bytes_in_prefix,
            "note": (
                "dom_hits_touched counts hits whose 16-byte q/t payload intersects the consumed "
                "prefix; the last hit may be partially consumed. dom_hits_fully_consumed counts "
                "only complete 16-byte hit payloads inside the prefix."),
        },
        "whitening": {
            **w_info,
            "function": "pulsar_entropy.core.whiten.sha256_counter_whiten_v2",
            "source_module_unchanged": True,
            "salt_policy_for_this_experiment": (
                "Fixed public reproducibility salt from SHA-256 of a fixed label "
                "(not a private salt, not extra entropy) so rerunning the same ODF gives "
                "identical output."),
            "salt_derivation": SALT_DERIVATION,
            "domain_sep_ascii": STAGE2_WHITEN_DOMAIN.decode("ascii"),
        },
        "mapping": {
            "function": "pulsar_entropy.core.map_digits.generate_dice",
            "method": mapped["mapping"],
            "accept_limit": mapped["accept_limit"],
            "bytes_consumed": mapped["bytes_consumed"],
            "bytes_accepted": mapped["bytes_accepted"],
            "bytes_discarded": mapped["bytes_discarded"],
            "empirical_discard_rate": mapped["empirical_discard_rate"],
            "take_from_index": mapped["take_from_index"],
            "take_count": mapped["take_count"],
        },
        "output": {
            "count": len(values),
            "min": min(values) if values else None,
            "max": max(values) if values else None,
            "sha256_of_txt": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "preview_first_200": "".join(map(str, values[:200])),
        },
        "honesty_notes": [
            "All q/t bytes are from a real IceCube public ODF file; no synthetic random bytes.",
            "Rerunning the same file does not create new physical entropy; output reproducibility "
            "comes from the fixed public salt and deterministic algorithm, not from new observation.",
            "ODF is calibrated/triggered/filtered DOM hit data, not raw PMT voltage waveform.",
            "Statistical tests are sanity checks, not a proof of cryptographic randomness.",
        ],
    }
    return {"values": values, "text": text, "report": report}


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate 1..6 dice from real IceCube ODF q,t hits")
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                    help="ODF or .odf.gz file (default: LargeNChSample_122252.odf.gz)")
    ap.add_argument("--outputs", type=int, nargs="+", default=[1000, 10000],
                    help="Output lengths in dice symbols")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "output")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    combined = {"source_file": str(args.source), "outputs": []}
    for n in args.outputs:
        res = generate_dice_from_odf(args.source, n)
        txt_path = args.out_dir / f"icecube_dice_{n}.txt"
        txt_path.write_text(res["text"], encoding="utf-8")
        rep = res["report"]
        rep["output"]["txt_file"] = str(txt_path.relative_to(ROOT))
        combined["outputs"].append(rep)
        print(f"n={n}: wrote {txt_path} ({len(res['text'].strip())} digits), "
              f"raw_bytes={rep['data_used']['raw_bytes_consumed_by_whitening']}, "
              f"hits_touched={rep['data_used']['dom_hits_touched']}, "
              f"hits_full={rep['data_used']['dom_hits_fully_consumed']}, "
              f"preview={rep['output']['preview_first_200'][:50]}...")
    combined["generated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (args.out_dir / "generation_report.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())