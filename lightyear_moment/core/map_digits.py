"""Unbiased rejection-sampling mapping from whitened bytes to decimal / dice / range outputs.

Stage-2 extends the stage-1 API with:
  * arbitrary inclusive integer ranges (including ranges larger than 256, using
    multi-byte big-endian draws and a maximal accepted interval);
  * optional 1-based extraction from an accepted-symbol stream
    (``take_from_index`` / ``take_count``);
  * decimal leading-zero control (``preserve_leading_zeros``);
  * output formatting helpers (continuous string / list / lines / space separated).

Index convention: positions are **1-based** over the sequence of *accepted*
symbols produced by rejection sampling from the whitened byte stream.  Thus
``take_from_index=520, take_count=8`` returns the 520th..527th accepted decimal
digits (zero-based byte offsets are never used in reports/CLI).
"""
from __future__ import annotations

from typing import Iterable, Optional

import numpy as np


def _range_geometry(low: int, high: int) -> tuple[int, int, int]:
    """Return (alphabet_size, bytes_per_draw, accept_limit) for [low, high]."""
    a = int(high) - int(low) + 1
    if a <= 0:
        raise ValueError("range size must be positive (high >= low)")
    k = 1
    space = 256
    while space < a:
        k += 1
        space *= 256
    limit = space - (space % a)
    return a, k, limit


def rejection_map(byte_stream: Iterable[int], n: Optional[int] = None,
                  low: int = 0, high: int = 1, *,
                  take_from_index: int = 1,
                  take_count: Optional[int] = None,
                  forbid_first_zero: bool = False) -> dict:
    """Map bytes uniformly to integers in ``[low, high]`` via rejection sampling.

    Alphabet size ``a = high-low+1``.  For ``a <= 256`` one byte is drawn:
    bytes with ``b >= 256 - (256 % a)`` are discarded, accepted bytes map to
    ``low + (b % a)`` (dice: a=6 -> limit 252; decimal: a=10 -> limit 250).
    For larger ranges, ``k`` bytes are drawn as an unsigned big-endian integer
    and discarded when it falls in the trailing non-uniform remainder; accepted
    draws map to ``low + (x % a)``.

    ``take_from_index`` is 1-based over accepted symbols.  ``take_count`` (or
    legacy ``n``) is the number of output symbols returned.  If
    ``forbid_first_zero`` is true, a zero drawn for the first returned output
    slot is rejected and redrawn (used for decimal
    ``preserve_leading_zeros=False``); it is counted in
    ``leading_zero_rejections``.
    """
    low = int(low)
    high = int(high)
    a, k_bytes, limit = _range_geometry(low, high)
    if take_count is not None:
        output_count = int(take_count)
    elif n is not None:
        output_count = int(n)
    else:
        raise ValueError("either n or take_count must be provided")
    if output_count <= 0:
        raise ValueError("output count must be positive")
    take_from_index = int(take_from_index)
    if take_from_index < 1:
        raise ValueError("take_from_index is 1-based and must be >= 1")

    out: list[int] = []
    bytes_consumed = 0
    bytes_accepted = 0
    bytes_discarded = 0
    draws_accepted = 0
    draws_rejected = 0
    accepted_index = 0
    leading_zero_rejections = 0

    it = iter(byte_stream)
    exhausted = False
    while len(out) < output_count and not exhausted:
        raw = bytearray()
        for _ in range(k_bytes):
            try:
                b = next(it)
            except StopIteration:
                exhausted = True
                break
            raw.append(int(b) & 0xFF)
            bytes_consumed += 1
        if len(raw) < k_bytes:
            break
        x = raw[0] if k_bytes == 1 else int.from_bytes(raw, "big")
        if x >= limit:
            draws_rejected += 1
            bytes_discarded += k_bytes
            continue
        draws_accepted += 1
        bytes_accepted += k_bytes
        accepted_index += 1
        if accepted_index < take_from_index:
            continue
        val = low + (x % a)
        if forbid_first_zero and len(out) == 0 and val == 0:
            leading_zero_rejections += 1
            continue
        out.append(val)

    if len(out) < output_count:
        raise ValueError(
            f"byte stream too short: only {len(out)}/{output_count} requested values collected "
            f"(take_from_index={take_from_index}, consumed {bytes_consumed} bytes, discarded {bytes_discarded})")

    values = np.asarray(out, dtype=np.int64 if (low < -32768 or high > 32767 or high > 1_000_000) else np.int64)
    acceptance = limit / float(256 ** k_bytes)
    return {
        "values": values,
        "n": output_count,
        "take_count": output_count,
        "low": low, "high": high, "alphabet_size": a,
        "bytes_per_draw": k_bytes,
        "accept_limit": limit,
        "acceptance_rate_theory": acceptance,
        "bytes_consumed": bytes_consumed,
        "bytes_accepted": bytes_accepted,
        "bytes_discarded": bytes_discarded,
        "draws_accepted": draws_accepted,
        "draws_rejected": draws_rejected,
        "empirical_discard_rate": (bytes_discarded / bytes_consumed) if bytes_consumed else 0.0,
        "take_from_index": take_from_index,
        "take_index_base": "1-based over accepted output symbols of the whitened stream",
        "prefix_accepted_discarded": max(0, take_from_index - 1),
        "stream_accepted_consumed": accepted_index,
        "forbid_first_zero": bool(forbid_first_zero),
        "leading_zero_rejections": leading_zero_rejections,
    }


def generate_dice(byte_stream: bytes, n: Optional[int] = 100_000, *,
                  take_from_index: int = 1, take_count: Optional[int] = None) -> dict:
    """Dice 1..6: accept b < 252, die = (b % 6) + 1."""
    res = rejection_map(byte_stream, n, 1, 6,
                        take_from_index=take_from_index, take_count=take_count)
    res["mapping"] = "b<252 accepted; die=(b%6)+1"
    return res


def generate_decimal_digits(byte_stream: bytes, n: Optional[int] = None, *,
                            preserve_leading_zeros: bool = True,
                            take_from_index: int = 1,
                            take_count: Optional[int] = None) -> dict:
    """Decimal digits 0..9: accept b < 250, digit = b % 10.

    ``preserve_leading_zeros=True`` (default) keeps leading zeros.  When false,
    a zero drawn for the first emitted output digit is discarded and redrawn;
    the count is recorded in ``leading_zero_rejections``.
    """
    res = rejection_map(byte_stream, n, 0, 9,
                        take_from_index=take_from_index, take_count=take_count,
                        forbid_first_zero=not preserve_leading_zeros)
    res["mapping"] = "b<250 accepted; digit=b%10"
    res["preserve_leading_zeros"] = bool(preserve_leading_zeros)
    return res


def generate_range(byte_stream: bytes, n: Optional[int], low: int, high: int, *,
                   take_from_index: int = 1, take_count: Optional[int] = None) -> dict:
    """Arbitrary inclusive integer range [low, high] (unbiased rejection)."""
    res = rejection_map(byte_stream, n, low, high,
                        take_from_index=take_from_index, take_count=take_count)
    k = res["bytes_per_draw"]
    res["mapping"] = (
        f"b<{res['accept_limit']} accepted; value=low+(b%{res['alphabet_size']})"
        if k == 1 else
        f"{k}-byte big-endian draw x<{res['accept_limit']} accepted; value=low+(x%{res['alphabet_size']})")
    return res


def format_values(values, fmt: str = "decimal", layout: str = "continuous") -> str:
    """Format mapped values as a continuous string, space-separated or lines."""
    vals = [int(v) for v in values]
    if layout == "lines":
        return "\n".join(str(v) for v in vals) + ("\n" if vals else "")
    if layout == "space":
        return " ".join(str(v) for v in vals) + ("\n" if vals else "")
    if layout == "continuous":
        if fmt == "decimal":
            return "".join(str(v) for v in vals) + ("\n" if vals else "")
        if fmt == "dice":
            return "".join(str(v) for v in vals) + ("\n" if vals else "")
        # Range values may be multi-digit: use single spaces to stay unambiguous,
        # unless every value is a single digit.
        if all(0 <= v <= 9 for v in vals):
            return "".join(str(v) for v in vals) + ("\n" if vals else "")
        return " ".join(str(v) for v in vals) + ("\n" if vals else "")
    raise ValueError("layout must be continuous|space|lines")
