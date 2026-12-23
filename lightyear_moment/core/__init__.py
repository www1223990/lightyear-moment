"""Core entropy processing modules."""
from .purify import purify, remove_dc, detrend_linear, first_difference, mad_clip_rows, mad_clip_flat, to_raw_bytes
from .whiten import sha256_counter_whiten, hkdf_whiten, csprng_bytes, generate_salt
from .map_digits import generate_dice, generate_decimal_digits, generate_range, rejection_map

__all__ = [
    "purify", "remove_dc", "detrend_linear", "first_difference", "mad_clip_rows", "to_raw_bytes",
    "sha256_counter_whiten", "hkdf_whiten", "csprng_bytes", "generate_salt",
    "generate_dice", "generate_decimal_digits", "generate_range", "rejection_map",
]