"""Time axis slicing utilities."""
from .slicer import (
    SliceSpec, SliceResult, SliceError, slice_source, parse_time_to_mjd,
    estimate_raw_samples_for_digits,
)
__all__ = ["SliceSpec", "SliceResult", "SliceError", "slice_source", "parse_time_to_mjd",
           "estimate_raw_samples_for_digits"]