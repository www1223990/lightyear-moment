"""Time-anchored sky selection and Anniversary Mode (stage 3).

Given an anchor UTC timestamp and observer latitude/longitude, compute local
sidereal time (LST), convert candidate pulsar J2000 equatorial coordinates to
horizontal coordinates (altitude/zenith), select the highest pulsar, locate a
real local raw observation file for it, and generate an index-addressed decimal
snippet from the stage-2 whitening + rejection-sampling stream.

Honesty rules:
* If the anchor time lies inside the selected pulsar's real observation
  coverage, the sub-integration block containing the anchor is sliced and the
  result is marked ``anchor_mode="observed_window"``.
* If the anchor time is outside coverage, the default is a hard error listing
  the available real coverage windows.  Only when the caller explicitly enables
  ``allow_phase_extrapolation`` may a real historical observation window be
  used; the result is then forcibly marked ``anchor_mode="phase_extrapolated"``
  and ``observed_waveform_at_anchor=false`` with an explicit disclaimer that the
  digits are NOT a real-time waveform recorded at the anchor instant.
* No private salt, seed, or raw payload content is returned or reported.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import os
import platform
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT, REPORTS_DIR, OUTPUTS_DIR, ensure_output_writable
from .catalog_data import extra_catalog_entries, source_info_for
from .pipeline import GenerateError, generate_entropy, protected_hashes
from .sources import open_source
from .sources.base import SourceError, iso_to_mjd, mjd_to_iso, sha256_file

SUPPORTED_DATA_SUFFIXES = (".rf", ".fits", ".fit", ".fil", ".sigmf-data", ".sigmf-meta")

# Offline curated table of REAL pulsars with published J2000 coordinates and
# real local raw observations shipped/verified in earlier stages.  No entries
# are fabricated.  psrqpy / ATNF query is attempted first when available.
BUILTIN_PULSARS: list[dict[str, Any]] = [
    {
        "name": "J0437-4715",
        "aliases": ["J0437-4715", "PSR J0437-4715", "J0437-4715"],
        "ra_j2000": "04:37:15.883",
        "dec_j2000": "-47:15:09.03",
        "spin_period_ms": 5.7574518,
        "coordinate_source": (
            "ATNF Pulsar Catalogue / Verbiest et al. 2008 (MNRAS 427, 664) J2000 "
            "RA 04:37:15.883, Dec -47:15:09.03; also arXiv:0808.1594"),
        "coordinate_source_urls": [
            "https://www.atnf.csiro.au/research/pulsar/psrcat/",
            "https://academic.oup.com/mnras/article/427/1/664/1033469",
            "https://arxiv.org/abs/0808.1594",
        ],
        "source_paths": ["data_raw/paf_241017_160822_B02.rf"],
        "source_note": "Parkes PAF real PSRFITS observation of J0437-4715 (primary stage-1 raw file).",
    },
    {
        "name": "J1022+1001",
        "aliases": ["J1022+1001", "PSR J1022+1001", "J1022+1001"],
        "ra_j2000": "10:22:57.9957",
        "dec_j2000": "+10:01:52.765",
        "spin_period_ms": 16.452982,
        "coordinate_source": (
            "Deller et al. 2016 (arXiv:1604.02367v3, Table 2) J2000 RA 10:22:57.9957(1), "
            "Dec +10:01:52.765(1); catalogue URL ATNF Pulsar Catalogue"),
        "coordinate_source_urls": [
            "https://arxiv.org/html/1604.02367v3",
            "https://www.atnf.csiro.au/research/pulsar/psrcat/",
        ],
        "source_paths": ["pulsar_entropy/data/downloads/paf_241013_233305_B01.rf"],
        "source_note": "Parkes PAF real PSRFITS observation of J1022+1001 downloaded from CSIRO DAP in stage 1.",
    },
    # The following entries are curated ATNF Pulsar Catalogue (v2.9.0) reference
    # stars for sky ranking.  They are intentionally catalog-only: no raw
    # observation file for them is shipped in this repository, so they are
    # never used as an entropy source.  Coordinates/periods are copied from
    # psrcat.db (ATNF Pulsar Catalogue; Manchester et al. 2005) and kept with
    # per-entry provenance.  P0(ms) = 1000 / F0(Hz).
    {
        "name": "J0835-4510",
        "aliases": ["J0835-4510", "PSR J0835-4510", "B0833-45", "Vela"],
        "ra_j2000": "08:35:20.61149",
        "dec_j2000": "-45:10:34.8751",
        "spin_period_ms": 89.3283850236,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=11.1946499395 Hz -> P0=1000/F0 ms; alias B0833-45 (Vela pulsar)."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J0534+2200",
        "aliases": ["J0534+2200", "PSR J0534+2200", "B0531+21", "Crab"],
        "ra_j2000": "05:34:31.93357",
        "dec_j2000": "+22:00:52.1927",
        "spin_period_ms": 33.3924123023,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=29.9469230 Hz -> P0=1000/F0 ms; alias B0531+21 (Crab pulsar)."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J1921+2153",
        "aliases": ["J1921+2153", "PSR J1921+2153", "B1919+21"],
        "ra_j2000": "19:21:44.815",
        "dec_j2000": "+21:53:02.25",
        "spin_period_ms": 1337.3021601895,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=0.7477741603725 Hz -> P0=1000/F0 ms; alias B1919+21."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J1713+0747",
        "aliases": ["J1713+0747", "PSR J1713+0747"],
        "ra_j2000": "17:13:49.5331917",
        "dec_j2000": "+07:47:37.49258",
        "spin_period_ms": 4.5701365982,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=218.8118404171605 Hz -> P0=1000/F0 ms."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J2145-0750",
        "aliases": ["J2145-0750", "PSR J2145-0750"],
        "ra_j2000": "21:45:50.457730",
        "dec_j2000": "-07:50:18.52879",
        "spin_period_ms": 16.0524239211,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=62.29588783082522 Hz -> P0=1000/F0 ms."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J0737-3039A",
        "aliases": ["J0737-3039A", "PSR J0737-3039A"],
        "ra_j2000": "07:37:51.248419",
        "dec_j2000": "-30:39:40.71431",
        "spin_period_ms": 22.6993785996,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=44.054069392744 Hz -> P0=1000/F0 ms; double-pulsar A."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J1909-3744",
        "aliases": ["J1909-3744", "PSR J1909-3744"],
        "ra_j2000": "19:09:47.4335785",
        "dec_j2000": "-37:44:14.51579",
        "spin_period_ms": 2.9471080705,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=339.31568712988951 Hz -> P0=1000/F0 ms."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
    {
        "name": "J2124-3358",
        "aliases": ["J2124-3358", "PSR J2124-3358"],
        "ra_j2000": "21:24:43.847830",
        "dec_j2000": "-33:58:44.9196",
        "spin_period_ms": 4.9311149451,
        "coordinate_source": (
            "ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24): RAJ/DECJ; "
            "F0=202.7938936996200 Hz -> P0=1000/F0 ms."),
        "coordinate_source_urls": ["https://www.atnf.csiro.au/research/pulsar/psrcat/"],
        "source_paths": [],
        "source_note": "ATNF catalogue-only reference entry; no real observation file shipped; NOT an entropy source.",
    },
]

CATALOG_URLS = [
    "https://www.atnf.csiro.au/research/pulsar/psrcat/",
    "https://heasarc.gsfc.nasa.gov/W3Browse/all/atnfpulsar.html",
]


class AnchorError(RuntimeError):
    """Raised when anniversary selection/generation cannot be done truthfully."""


# ---------------------------------------------------------------------------
# coordinate / time helpers
# ---------------------------------------------------------------------------
def parse_ra_to_deg(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value) % 360.0
    s = str(value).strip()
    parts = s.split(":")
    if len(parts) == 3:
        h, m, sec = (float(x) for x in parts)
        return ((h + m / 60.0 + sec / 3600.0) * 15.0) % 360.0
    if len(parts) == 2:
        h, m = (float(x) for x in parts)
        return ((h + m / 60.0) * 15.0) % 360.0
    # plain numeric string treated as degrees via explicit *_deg fields only
    raise ValueError(f"cannot parse RA string {value!r}; expected 'HH:MM:SS' or use ra_deg")


def parse_dec_to_deg(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    sign = -1.0 if s.startswith("-") else 1.0
    s = s.lstrip("+-")
    parts = s.split(":")
    if len(parts) == 3:
        d, m, sec = (float(x) for x in parts)
        return sign * (d + m / 60.0 + sec / 3600.0)
    if len(parts) == 2:
        d, m = (float(x) for x in parts)
        return sign * (d + m / 60.0)
    raise ValueError(f"cannot parse Dec string {value!r}; expected '[+-]DD:MM:SS' or use dec_deg")


def parse_anchor_time(value: Any) -> tuple[datetime, float, str]:
    """Parse ISO8601 UTC (Z/offset, naive treated as UTC) or 'MJD <x>' / numeric MJD."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
    else:
        s = str(value).strip()
        if s.lower().startswith("mjd"):
            mjd = float(s.split()[1] if " " in s else s[3:])
            return _mjd_tuple(mjd)
        try:
            mjd = float(s)
            return _mjd_tuple(mjd)
        except ValueError:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
    mjd = dt.timestamp() / 86400.0 + 40587.0
    iso = dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return dt, mjd, iso


def _mjd_tuple(mjd: float) -> tuple[datetime, float, str]:
    dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=float(mjd) - 40587.0)
    iso = dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return dt, float(mjd), iso


def julian_date_from_mjd(mjd: float) -> float:
    return float(mjd) + 2400000.5


def gmst_deg_from_mjd(mjd: float) -> float:
    """Greenwich mean sidereal time (degrees, IAU 1982 approximation)."""
    jd = julian_date_from_mjd(mjd)
    T = (jd - 2451545.0) / 36525.0
    g = (280.46061837 + 360.98564736629 * (jd - 2451545.0)
         + 0.000387933 * T * T - T * T * T / 38710000.0)
    return g % 360.0


def lst_deg_from_mjd(mjd: float, longitude_east_deg: float) -> float:
    return (gmst_deg_from_mjd(mjd) + float(longitude_east_deg)) % 360.0


def equatorial_to_horizontal(lst_deg: float, lat_deg: float, ra_deg: float, dec_deg: float) -> dict:
    """Convert equatorial (RA, Dec) to horizontal altitude/zenith/azimuth (degrees)."""
    lst = math.radians(lst_deg % 360.0)
    lat = math.radians(float(lat_deg))
    ra = math.radians(float(ra_deg) % 360.0)
    dec = math.radians(float(dec_deg))
    hour_angle_deg = ((lst_deg - ra_deg + 180.0) % 360.0) - 180.0
    H = math.radians(hour_angle_deg)
    sin_alt = math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(H)
    sin_alt = max(-1.0, min(1.0, sin_alt))
    alt_deg = math.degrees(math.asin(sin_alt))
    zenith_deg = 90.0 - alt_deg
    # azimuth measured eastward from north
    az = math.atan2(
        -math.sin(H) * math.cos(dec),
        math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(H),
    )
    az_deg = math.degrees(az) % 360.0
    return {
        "hour_angle_deg": float(hour_angle_deg),
        "altitude_deg": float(alt_deg),
        "zenith_deg": float(zenith_deg),
        "azimuth_deg_east_of_north": float(az_deg),
        "above_horizon": bool(alt_deg > 0.0),
    }


def _normalize_name(name: str) -> str:
    return str(name).replace(" ", "").replace("PSR", "").upper()


# ---------------------------------------------------------------------------
# catalogue loading
# ---------------------------------------------------------------------------
def _parse_catalog_entry(raw: dict, base_dir: Path) -> dict:
    if "name" not in raw:
        raise AnchorError("catalog entry missing 'name'")
    name = str(raw["name"]).strip()
    if "ra_deg" in raw and raw["ra_deg"] is not None:
        ra_deg = float(raw["ra_deg"])
        ra_str = str(raw.get("ra_j2000", f"{ra_deg:.8f} deg"))
    elif "ra_j2000" in raw:
        ra_str = str(raw["ra_j2000"])
        ra_deg = parse_ra_to_deg(ra_str)
    elif "ra" in raw:
        ra_str = str(raw["ra"])
        ra_deg = parse_ra_to_deg(ra_str)
    else:
        raise AnchorError(f"catalog entry {name!r} has no RA field")
    if "dec_deg" in raw and raw["dec_deg"] is not None:
        dec_deg = float(raw["dec_deg"])
        dec_str = str(raw.get("dec_j2000", f"{dec_deg:.8f} deg"))
    elif "dec_j2000" in raw:
        dec_str = str(raw["dec_j2000"])
        dec_deg = parse_dec_to_deg(dec_str)
    elif "dec" in raw:
        dec_str = str(raw["dec"])
        dec_deg = parse_dec_to_deg(dec_str)
    else:
        raise AnchorError(f"catalog entry {name!r} has no Dec field")
    if not (-90.0 <= dec_deg <= 90.0):
        raise AnchorError(f"catalog entry {name!r} Dec {dec_deg} out of range")
    raw_sources = raw.get("source_paths") or raw.get("source_files") or raw.get("source_file")
    if raw_sources is None:
        raw_sources = []
    if isinstance(raw_sources, str):
        raw_sources = [raw_sources]
    resolved: list[str] = []
    for s in raw_sources:
        p = Path(str(s))
        if not p.is_absolute():
            cand = (base_dir / p)
            if not cand.exists():
                cand = PROJECT_ROOT / p
            p = cand
        if p.is_dir():
            for q in sorted(p.iterdir(), key=lambda x: x.name):
                lname = q.name.lower()
                if not q.is_file():
                    continue
                if lname.endswith((".rf", ".fits", ".fit", ".fil", ".sigmf-data")):
                    resolved.append(str(q.resolve()))
                elif lname.endswith(".sigmf-meta"):
                    data_sib = q.with_name(q.name[:-len(".sigmf-meta")] + ".sigmf-data")
                    if not data_sib.exists():
                        resolved.append(str(q.resolve()))
        else:
            resolved.append(str(p.resolve()))
    entry = {
        "name": name,
        "aliases": [str(x) for x in raw.get("aliases", [name])],
        "ra_j2000": ra_str,
        "dec_j2000": dec_str,
        "ra_deg": float(ra_deg),
        "dec_deg": float(dec_deg),
        "spin_period_ms": float(raw["spin_period_ms"]) if raw.get("spin_period_ms") is not None else None,
        "coordinate_source": str(raw.get("coordinate_source", "user-supplied local catalog entry")),
        "coordinate_source_urls": list(raw.get("coordinate_source_urls", [])),
        "source_paths": resolved,
        "observation_available": bool(resolved),
        "catalog_only": not bool(resolved),
        "source_note": raw.get("source_note"),
    }
    return entry


def _builtin_entries() -> list[dict]:
    out = []
    seen: set[str] = set()

    def _append(raw: dict, *, from_extra: bool = False) -> None:
        name = str(raw["name"]).strip()
        if name in seen:
            return
        seen.add(name)
        e = dict(raw)
        e["aliases"] = list(raw.get("aliases") or [name])
        e["ra_deg"] = parse_ra_to_deg(raw["ra_j2000"])
        e["dec_deg"] = parse_dec_to_deg(raw["dec_j2000"])
        e["source_paths"] = [str((PROJECT_ROOT / p).resolve()) for p in (raw.get("source_paths") or [])]
        e["observation_available"] = bool(e["source_paths"])
        e["catalog_only"] = not bool(e["source_paths"])
        # Attach public online-source hints (Nanshan/CTPA/CSIRO) without
        # changing the local-file observation availability above.
        info = source_info_for(name)
        for key in ("online_sources", "nanshan_object", "ctpa_profile", "fast_dataset_id"):
            if key in info:
                e[key] = info[key]
        out.append(e)

    for raw in BUILTIN_PULSARS:
        _append(raw)
    for raw in extra_catalog_entries():
        _append(raw, from_extra=True)
    return out


def _try_psrqpy_entries() -> tuple[Optional[list[dict]], Optional[str]]:
    """Attempt to obtain coordinates from psrqpy/ATNF; return (entries, reason)."""
    if importlib.util.find_spec("psrqpy") is None:
        return None, "psrqpy is not installed in this environment; using offline curated catalogue of known real pulsars"
    try:
        import psrqpy  # type: ignore
        query = psrqpy.QueryATNF(params=["JName", "RAJ", "DECJ", "P0"])
        df = query.pandas
        builtin = _builtin_entries()
        by_name = {_normalize_name(e["name"]): e for e in builtin}
        found = []
        for _, row in df.iterrows():
            jname = _normalize_name(row.get("JName", ""))
            if jname in by_name:
                base = dict(by_name[jname])
                if row.get("RAJ") is not None and str(row.get("RAJ")) not in ("", "nan", "None"):
                    base["ra_j2000"] = str(row["RAJ"])
                    base["ra_deg"] = parse_ra_to_deg(str(row["RAJ"]))
                if row.get("DECJ") is not None and str(row.get("DECJ")) not in ("", "nan", "None"):
                    base["dec_j2000"] = str(row["DECJ"])
                    base["dec_deg"] = parse_dec_to_deg(str(row["DECJ"]))
                if row.get("P0") is not None:
                    try:
                        p0 = float(row["P0"])
                        if math.isfinite(p0) and p0 > 0:
                            base["spin_period_ms"] = p0 * 1000.0
                    except Exception:
                        pass
                base["coordinate_source"] = "ATNF Pulsar Catalogue via psrqpy QueryATNF (J2000)"
                base["coordinate_source_urls"] = CATALOG_URLS
                found.append(base)
        if found:
            matched = {_normalize_name(e["name"]) for e in found}
            for key, base in by_name.items():
                if key not in matched:
                    found.append(dict(base))
            return found, None
        return None, "psrqpy QueryATNF returned none of the local real-observation pulsars; using offline curated catalogue"
    except Exception as exc:  # network, API or psrqpy error
        return None, f"psrqpy/ATNF query unavailable ({type(exc).__name__}: {str(exc)[:160]}); using offline curated catalogue of known real pulsars"


def load_catalog(catalog_path: Optional[str | os.PathLike] = None) -> tuple[list[dict], dict]:
    """Load local user catalog (JSON/CSV) or ATNF/psrqpy/offline curated catalogue."""
    if catalog_path is not None:
        p = Path(catalog_path)
        if not p.is_file():
            raise AnchorError(f"catalog file not found: {p}")
        suffix = p.suffix.lower()
        entries_raw: list[dict] = []
        if suffix == ".json":
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                entries_raw = list(obj.get("pulsars", obj.get("entries", [])))
            elif isinstance(obj, list):
                entries_raw = obj
            else:
                raise AnchorError("local catalog JSON must be a list or object with 'pulsars'")
        elif suffix == ".csv":
            with open(p, "r", encoding="utf-8", newline="") as f:
                entries_raw = list(csv.DictReader(f))
        else:
            raise AnchorError("local catalog must be .json or .csv")
        if not entries_raw:
            raise AnchorError(f"local catalog is empty: {p}")
        entries = [_parse_catalog_entry(dict(r), p.parent) for r in entries_raw]
        info = {
            "mode": "local_user_catalog",
            "path": str(p.resolve()),
            "sha256": sha256_file(str(p)),
            "psrqpy_available": bool(importlib.util.find_spec("psrqpy") is not None),
            "source_urls": CATALOG_URLS,
            "provenance_note": "User-supplied local pulsar catalog; entries and source file paths are recorded as provided; no fabricated entries added.",
            "entry_names": [e["name"] for e in entries],
        }
        return entries, info

    psrqpy_available = bool(importlib.util.find_spec("psrqpy") is not None)
    entries, reason = _try_psrqpy_entries()
    if entries is not None:
        info = {
            "mode": "psrqpy_atnf_query",
            "path": None,
            "psrqpy_available": True,
            "fallback_reason": None,
            "source_urls": CATALOG_URLS,
            "provenance_note": "Coordinates queried from ATNF Pulsar Catalogue via psrqpy; local real observation file mapping supplied by curated real-file table.",
            "entry_names": [e["name"] for e in entries],
        }
        return entries, info
    entries = _builtin_entries()
    info = {
        "mode": "offline_builtin_known_real_pulsars",
        "path": None,
        "psrqpy_available": psrqpy_available,
        "fallback_reason": reason,
        "source_urls": CATALOG_URLS,
        "provenance_note": (
            "No fabricated catalogue entries: offline table contains known real pulsars with published J2000 "
            "coordinates and periods from ATNF Pulsar Catalogue v2.9.0 (psrcat.db, accessed 2026-12-24) / literature. "
            "Only J0437-4715 and J1022+1001 have real local stage-1 PSRFITS observation files shipped and are eligible "
            "as local entropy sources; the other entries are catalog-only sky-ranking references. Of those, 8 are the "
            "curated historical reference stars and 127 are real public online-source pulsars verified from the XAO "
            "Nanshan 25 m archive (72 additional objects), CTPA DR1 FAST polarization profile archive (54 additional "
            "objects), and the ScienceDB FAST single-pulse PSRFITS archive for PSR J1922+3745 (1 additional object), "
            "with coordinates from the same ATNF v2.9.0 catalogue/literature (and the published FAST timing solution "
            "for J1922+3745); online files are downloaded on demand and are not shipped in the repository. "
            "psrqpy is not installed in this environment."),
        "entry_names": [e["name"] for e in entries],
        "entries": [{
            "name": e["name"], "ra_j2000": e["ra_j2000"], "dec_j2000": e["dec_j2000"],
            "ra_deg": e["ra_deg"], "dec_deg": e["dec_deg"],
            "spin_period_ms": e["spin_period_ms"], "coordinate_source": e["coordinate_source"],
            "coordinate_source_urls": e["coordinate_source_urls"],
            "source_paths": e["source_paths"],
            "observation_available": bool(e.get("observation_available")),
            "catalog_only": bool(e.get("catalog_only")),
            "online_sources": e.get("online_sources"),
            "nanshan_object": e.get("nanshan_object"),
            "ctpa_profile": e.get("ctpa_profile"),
            "fast_dataset_id": e.get("fast_dataset_id"),
        } for e in entries],
    }
    return entries, info


# ---------------------------------------------------------------------------
# sky ranking and observation file lookup
# ---------------------------------------------------------------------------
def rank_candidates(entries: list[dict], anchor_mjd: float, lat_deg: float, lon_deg: float) -> tuple[list[dict], dict]:
    if not entries:
        raise AnchorError("pulsar catalog is empty")
    lst = lst_deg_from_mjd(anchor_mjd, lon_deg)
    ranked = []
    for e in entries:
        horiz = equatorial_to_horizontal(lst, lat_deg, e["ra_deg"], e["dec_deg"])
        ranked.append({
            "name": e["name"],
            "ra_j2000": e["ra_j2000"],
            "dec_j2000": e["dec_j2000"],
            "ra_deg": float(e["ra_deg"]),
            "dec_deg": float(e["dec_deg"]),
            "spin_period_ms": e.get("spin_period_ms"),
            "coordinate_source": e.get("coordinate_source"),
            "coordinate_source_urls": e.get("coordinate_source_urls", []),
            "source_paths": list(e.get("source_paths", [])),
            "observation_available": bool(e.get("source_paths")),
            "catalog_only": not bool(e.get("source_paths")),
            "source_note": e.get("source_note"),
            **horiz,
        })
    ranked.sort(key=lambda r: (-r["altitude_deg"], r["name"]))
    sky = {
        "method": (
            "GMST via IAU 1982 polynomial from UTC/MJD + east longitude -> LST; equatorial-to-horizontal "
            "using J2000 RA/Dec; no precession/nutation/refraction applied; adequate for selecting the "
            "highest pulsar but not for precision pointing."),
        "gmst_deg": float(gmst_deg_from_mjd(anchor_mjd)),
        "lst_deg": float(lst),
        "lst_hours": float((lst / 15.0) % 24.0),
        "observer_lat_deg": float(lat_deg),
        "observer_lon_deg_east": float(lon_deg),
        "ranking_rule": (
            "all catalog entries sorted by highest altitude_deg (equivalently smallest zenith_deg), ties broken by name; "
            "anniversary generation only selects among entries with observation_available (local real file)"),
    }
    return ranked, sky


def _inspect_source_safe(path: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    try:
        src = open_source(path)
        md = src.inspect()
        return {
            "path": os.path.abspath(path),
            "sha256": md.sha256,
            "source_id": md.source_id,
            "target": md.target,
            "telescope": md.telescope,
            "format": md.format,
            "adapter": md.adapter,
            "start_utc": md.start_utc,
            "end_utc": md.end_utc,
            "start_mjd": float(md.start_mjd),
            "end_mjd": float(md.end_mjd),
            "duration_seconds": float(md.duration_seconds),
            "n_blocks": int(md.n_blocks),
            "block_windows": [{
                "index": b.index, "start_utc": b.start_utc, "end_utc": b.end_utc,
                "start_mjd": float(b.start_mjd), "end_mjd": float(b.end_mjd),
                "nominal_duration_seconds": float(b.nominal_duration_seconds),
            } for b in md.blocks],
            "_md": md,
            "_adapter": src,
        }
    except Exception:
        return None


def _resolve_observation_files(entry: dict, anchor_mjd: float) -> tuple[dict, list[dict]]:
    paths = list(entry.get("source_paths") or [])
    if not paths:
        raise AnchorError(
            f"selected pulsar {entry['name']} has no local real observation file configured; "
            f"refusing to fabricate data. Provide a local catalog entry with source_file/source_paths "
            f"pointing to a real PSRFITS/.fil/SigMF observation.")
    inspected = []
    for p in paths:
        info = _inspect_source_safe(p)
        if info is not None:
            inspected.append(info)
    if not inspected:
        raise AnchorError(
            f"no readable real observation file exists for selected pulsar {entry['name']} "
            f"(configured paths: {paths}); refusing to fabricate data.")
    covering = [i for i in inspected
                if (i["start_mjd"] - 1e-9) <= anchor_mjd <= (i["end_mjd"] + 1e-9)]
    if covering:
        chosen = covering[0]
    else:
        # for extrapolation choose the observation file whose coverage is closest to anchor? use earliest for deterministic, record all.
        inspected_sorted = sorted(inspected, key=lambda i: (i["start_mjd"], i["path"]))
        chosen = inspected_sorted[0]
    windows = [{
        "path": i["path"], "sha256": i["sha256"], "target": i["target"],
        "start_utc": i["start_utc"], "end_utc": i["end_utc"],
        "start_mjd": i["start_mjd"], "end_mjd": i["end_mjd"],
    } for i in inspected]
    chosen = dict(chosen)
    chosen["available_real_coverage_windows"] = windows
    return chosen, windows


# ---------------------------------------------------------------------------
# main anniversary routine
# ---------------------------------------------------------------------------
def run_anniversary(
    anchor_time: Any,
    anchor_lat: Optional[float] = None,
    anchor_lon: Optional[float] = None,
    *,
    start_index: int = 520,
    take_count: int = 8,
    digit_mode: str = "decimal",
    allow_phase_extrapolation: bool = False,
    out_path: Optional[str | os.PathLike] = None,
    report_path: Optional[str | os.PathLike] = None,
    catalog_path: Optional[str | os.PathLike] = None,
    mad_k: float = 4.0,
    allow_protected_overwrite: bool = False,
    pulsar_name: Optional[str] = None,
    source_overrides: Optional[dict[str, str]] = None,
) -> dict:
    if digit_mode != "decimal":
        raise AnchorError("anniversary mode currently supports --digit-mode decimal only")
    if int(start_index) < 1:
        raise AnchorError("--start-index is 1-based and must be >= 1")
    if int(take_count) <= 0:
        raise AnchorError("--take-count must be positive")
    observer_location_assumed = (anchor_lat is None or anchor_lon is None)
    lat = 0.0 if anchor_lat is None else float(anchor_lat)
    lon = 0.0 if anchor_lon is None else float(anchor_lon)
    if not (-90.0 <= lat <= 90.0):
        raise AnchorError("--anchor-lat must be within [-90, 90] degrees")
    if not (-180.0 <= lon <= 180.0):
        raise AnchorError("--anchor-lon must be within [-180, 180] degrees (east positive)")

    anchor_dt, anchor_mjd, anchor_iso = parse_anchor_time(anchor_time)
    entries, catalog_info = load_catalog(catalog_path)
    if source_overrides:
        by_norm = {_normalize_name(k): v for k, v in source_overrides.items()}
        updated = []
        for e in entries:
            e2 = dict(e)
            ov = by_norm.get(_normalize_name(e["name"]))
            if ov:
                e2["source_paths"] = [ov]
            updated.append(e2)
        entries = updated
    ranked, sky = rank_candidates(entries, anchor_mjd, lat, lon)
    requested_pulsar_entry = None
    if pulsar_name:
        target_norm = _normalize_name(str(pulsar_name))
        for e in entries:
            aliases = {_normalize_name(a) for a in (e.get("aliases") or [e["name"]])}
            if _normalize_name(e["name"]) == target_norm or target_norm in aliases:
                requested_pulsar_entry = e
                break
        if requested_pulsar_entry is None:
            raise AnchorError(
                f"pulsar {pulsar_name!r} is not present in the loaded catalog "
                f"(entries: {', '.join(e['name'] for e in entries)})")
        selected_rank = next(r for r in ranked if r["name"] == requested_pulsar_entry["name"])
        if not selected_rank.get("observation_available"):
            raise AnchorError(
                f"pulsar {requested_pulsar_entry['name']} has no real observation file configured; "
                f"refusing to fabricate data.")
        catalog_only_skipped_above = []
        selection_rule = (
            "explicit user-selected pulsar from catalog; the real observation file was resolved "
            "by the online-first source resolver (or verified local/cache fallback)")
        highest_altitude_selected = False
    else:
        eligible = [r for r in ranked if r.get("observation_available")]
        if not eligible:
            raise AnchorError(
                "no catalog entry has a local real observation file configured; refusing to fabricate a waveform. "
                "Provide a local catalog entry with source_file/source_paths pointing to a real observation.")
        selected_rank = eligible[0]
        catalog_only_skipped_above = [
            {"name": r["name"], "altitude_deg": r["altitude_deg"],
             "reason": "catalog-only reference entry (no local real observation file); not used as entropy source"}
            for r in ranked
            if (not r.get("observation_available")) and r["altitude_deg"] > selected_rank["altitude_deg"]
        ]
        selection_rule = (
            "highest altitude at anchor time among catalog entries with a local real observation file; "
            "catalog-only reference entries are ranked for sky context but never used as entropy sources")
        highest_altitude_selected = True
    entry = next(e for e in entries if e["name"] == selected_rank["name"])
    observation, available_windows = _resolve_observation_files(entry, anchor_mjd)
    md = observation["_md"]
    src = observation["_adapter"]

    inside = (md.start_mjd - 1e-9) <= anchor_mjd <= (md.end_mjd + 1e-9)

    if not inside and not allow_phase_extrapolation:
        windows_text = "; ".join(
            f"{w['path']} [{w['start_utc']} .. {w['end_utc']}] (MJD {w['start_mjd']:.8f} .. {w['end_mjd']:.8f})"
            for w in available_windows)
        raise AnchorError(
            f"anchor_time {anchor_iso} (MJD {anchor_mjd:.8f}) is OUTSIDE the real observation coverage of "
            f"selected pulsar {entry['name']} (highest altitude {selected_rank['altitude_deg']:.2f} deg). "
            f"Available real observation windows: {windows_text}. "
            f"Refusing to fabricate or replay data as if it were recorded at the anchor time. "
            f"Set allow_phase_extrapolation=true to explicitly request a phase-extrapolated result, "
            f"which will be forcibly marked anchor_mode='phase_extrapolated' and NOT presented as "
            f"a real anchor-time waveform.")

    phase_info = None
    if inside:
        anchor_mode = "observed_window"
        phase_extrapolated = False
        observed_at_anchor = True
        # Choose the real sub-integration block containing the anchor time.
        blocks = [b for b in md.blocks if b.start_mjd - 1e-9 <= anchor_mjd <= b.end_mjd + 1e-9]
        if blocks:
            # prefer block whose half-open interval contains anchor; else last containing block
            half_open = [b for b in blocks if b.start_mjd - 1e-9 <= anchor_mjd < b.end_mjd - 1e-9]
            block = half_open[0] if half_open else blocks[-1]
        else:
            block = min(md.blocks, key=lambda b: min(abs(anchor_mjd - b.start_mjd), abs(anchor_mjd - b.end_mjd)))
        slice_start = block.start_utc
        slice_duration = max(1e-6, (block.end_mjd - block.start_mjd) * 86400.0)
        slice_policy = (
            "anchor time lies inside real coverage; PSFITS fold-mode data are integrated per SUBINT block, "
            "so the real sub-integration block whose time range contains the anchor is sliced whole "
            "(no phase extrapolation; no synthetic waveform).")
        honesty_note = (
            "Output digits are derived from the real observation block containing the anchor timestamp "
            "through purification, SHA-256 counter whitening with an in-memory private salt, and decimal "
            "rejection sampling. The block is integrated fold-mode data, not a raw time series at sub-block "
            "resolution; anchor_mode='observed_window' means the selected block really covers the anchor time.")
    else:
        anchor_mode = "phase_extrapolated"
        phase_extrapolated = True
        observed_at_anchor = False
        block = sorted(md.blocks, key=lambda b: (b.start_mjd, b.index))[0]
        slice_start = block.start_utc
        slice_duration = max(1e-6, (block.end_mjd - block.start_mjd) * 86400.0)
        slice_policy = (
            "anchor time is outside real coverage; explicit allow_phase_extrapolation=true was set, "
            "so a real historical observation block (earliest block of the selected pulsar) is used; "
            "result is forcibly marked phase_extrapolated and is NOT a waveform recorded at the anchor instant.")
        offset_seconds = (anchor_mjd - block.start_mjd) * 86400.0
        spin_ms = entry.get("spin_period_ms")
        spin_s = (float(spin_ms) / 1000.0) if spin_ms else None
        approx_cycles = (offset_seconds / spin_s) if spin_s else None
        phase_info = {
            "anchor_time_utc": anchor_iso,
            "anchor_time_mjd": float(anchor_mjd),
            "real_data_window_start_utc": block.start_utc,
            "real_data_window_end_utc": block.end_utc,
            "real_file_coverage_start_utc": md.start_utc,
            "real_file_coverage_end_utc": md.end_utc,
            "offset_anchor_minus_data_start_seconds": float(offset_seconds),
            "offset_anchor_minus_data_start_days": float(offset_seconds / 86400.0),
            "pulsar_spin_period_ms": spin_ms,
            "pulsar_spin_period_source": (
                "ATNF Pulsar Catalogue approximate spin period (offline curated value); no local .par "
                "timing ephemeris file is present in this project"),
            "par_file_present_locally": False,
            "approx_abs_spin_cycles_offset": float(abs(approx_cycles)) if approx_cycles is not None else None,
            "phase_extrapolation_formula_note": (
                "Illustrative phase-cycle offset only: |Delta_phase_cycles| ~= |t_anchor - t_data_start| / P_spin. "
                "No phase-resolved waveform or pulse profile was reconstructed or fabricated; the real historical "
                "observation block listed above is the actual entropy source."),
            "strict_disclaimer_cn": (
                "非该时刻实时原始观测信号：锚点时刻位于真实观测覆盖窗口之外，输出数字来自该脉冲星真实历史"
                "观测数据的净化/白化/拒绝采样流；锚点仅通过脉冲周期做说明性相位外推，绝不冒充该时刻实时录制的波形。"),
            "strict_disclaimer_en": (
                "NOT a real-time raw observation signal at the anchor instant. The anchor time is outside the "
                "real coverage; digits come from a real historical observation block of this pulsar, and the "
                "anchor timestamp is related only by an illustrative spin-phase cycle extrapolation."),
            "observed_waveform_at_anchor": False,
        }
        honesty_note = phase_info["strict_disclaimer_cn"]

    # output & report default paths
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    star_safe = selected_rank["name"].replace("+", "p").replace("-", "m")
    if out_path is None:
        out_path = str(OUTPUTS_DIR / f"anniversary_{star_safe}_{anchor_mode}_{stamp}.txt")
    out_path = os.path.abspath(os.fspath(out_path))
    if report_path is None:
        report_path = str(REPORTS_DIR / f"anniversary_{star_safe}_{anchor_mode}_{stamp}.json")
    report_path = os.path.abspath(os.fspath(report_path))
    try:
        ensure_output_writable(out_path, force=allow_protected_overwrite, label="anniversary output")
        ensure_output_writable(report_path, force=allow_protected_overwrite, label="anniversary report")
    except ValueError as exc:
        raise AnchorError(str(exc)) from exc
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    os.makedirs(os.path.dirname(report_path), exist_ok=True)

    try:
        with tempfile.TemporaryDirectory(prefix="pulsar_anchor_") as td:
            internal_report = os.path.join(td, "internal_stage2_report.json")
            gen_rep = generate_entropy(
                [observation["path"]],
                out_path=out_path,
                report_path=internal_report,
                merge_mode="sequential",
                start_time=slice_start,
                duration_seconds=slice_duration,
                out_format="decimal",
                preserve_leading_zeros=True,
                expand_mode="direct_extract",
                take_from_index=int(start_index),
                take_count=int(take_count),
                mad_k=mad_k,
                allow_phase_extrapolation=False,
                allow_protected_overwrite=allow_protected_overwrite,
            )
            internal_sha = sha256_file(internal_report)
    except (GenerateError, SourceError, ValueError) as exc:
        raise AnchorError(f"stage-2 generation failed in anniversary mode: {exc}") from exc

    out_text = Path(out_path).read_text(encoding="utf-8").strip()
    digits = "".join(ch for ch in out_text if ch.isdigit())
    out_sha = sha256_file(out_path)

    src_window = gen_rep["actual_sliced_window"]["per_source"][0]
    actual_start_utc = src_window.get("actual_start_utc")
    actual_start_mjd = src_window.get("actual_start_mjd")
    actual_end_utc = src_window.get("actual_end_utc")
    actual_end_mjd = src_window.get("actual_end_mjd")
    anchor_in_actual = bool(
        actual_start_mjd is not None and actual_end_mjd is not None
        and actual_start_mjd - 1e-9 <= anchor_mjd <= actual_end_mjd + 1e-9)
    if anchor_mode == "observed_window" and not anchor_in_actual:
        raise AnchorError(
            "internal honesty check failed: observed_window slice actual window does not contain the anchor time; "
            "refusing to report observed_window")

    # avoid huge internal objects in report
    obs_clean = {k: v for k, v in observation.items() if not k.startswith("_")}
    for w in obs_clean.get("available_real_coverage_windows", []):
        pass
    pur = gen_rep["purification"]["per_source"][0]
    rs = gen_rep["rejection_sampling"]
    wi = gen_rep["whitening"]["info"]
    report = {
        "stage": "stage3_anniversary",
        "package": "lightyear_moment",
        "package_version": gen_rep.get("package_version"),
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "anchor_mode": anchor_mode,
        "anchor_mode_meaning": {
            "observed_window": "anchor time lies inside the real observation coverage; the real sub-integration block covering the anchor was sliced",
            "phase_extrapolated": "anchor time lies outside real coverage; explicit opt-in phase extrapolation flag set; digits come from a real historical observation block, NOT a real-time waveform at the anchor instant",
        }[anchor_mode],
        "anchor_input": {
            "requested_anchor_time": str(anchor_time),
            "anchor_time_utc": anchor_iso,
            "anchor_time_mjd": float(anchor_mjd),
            "anchor_lat_deg": lat,
            "anchor_lon_deg_east": lon,
            "lon_convention": "east-positive longitude in degrees",
            "observer_location_assumed": bool(observer_location_assumed),
            "observer_location_note": (
                "No observer latitude/longitude was supplied; sky altitude is computed for 0,0 only "
                "for report transparency. Explicit pulsar selection does not depend on sky ranking."
                if observer_location_assumed else "Observer latitude/longitude supplied by caller."),
        },
        "catalog": catalog_info,
        "sky_calculation": sky,
        "candidates_ranked": ranked,
        "selected_pulsar": {
            "name": selected_rank["name"],
            "ra_j2000": selected_rank["ra_j2000"],
            "dec_j2000": selected_rank["dec_j2000"],
            "ra_deg": selected_rank["ra_deg"],
            "dec_deg": selected_rank["dec_deg"],
            "altitude_deg": selected_rank["altitude_deg"],
            "zenith_deg": selected_rank["zenith_deg"],
            "hour_angle_deg": selected_rank["hour_angle_deg"],
            "azimuth_deg_east_of_north": selected_rank["azimuth_deg_east_of_north"],
            "above_horizon": selected_rank["above_horizon"],
            "spin_period_ms": selected_rank.get("spin_period_ms"),
            "coordinate_source": selected_rank.get("coordinate_source"),
            "coordinate_source_urls": selected_rank.get("coordinate_source_urls", []),
            "local_real_observation_available": bool(selected_rank.get("observation_available")),
            "selection_rule": selection_rule,
            "highest_altitude_selected": highest_altitude_selected,
            "catalog_only_entries_skipped_above": catalog_only_skipped_above,
        },
        "source_file": obs_clean,
        "source_file_sha256": observation["sha256"],
        "availability_check": {
            "anchor_inside_real_coverage": bool(inside),
            "available_real_coverage_windows": available_windows,
        },
        "requested_window": {
            "anchor_time_utc": anchor_iso,
            "anchor_time_mjd": float(anchor_mjd),
            "requested_data_slice_block_index": int(block.index),
            "requested_data_slice_start_utc": slice_start,
            "requested_data_slice_duration_seconds": float(slice_duration),
            "slice_policy": slice_policy,
        },
        "actual_sliced_window": {
            "start_utc": actual_start_utc,
            "end_utc": actual_end_utc,
            "start_mjd": actual_start_mjd,
            "end_mjd": actual_end_mjd,
            "duration_seconds": src_window.get("actual_duration_seconds"),
            "block_indices": src_window.get("block_indices"),
            "time_selection": src_window.get("time_selection"),
            "time_end_approximate": bool(src_window.get("time_end_approximate", False)),
            "phase_extrapolated_from_slicer": bool(src_window.get("phase_extrapolated", False)),
            "anchor_time_inside_actual_sliced_window": anchor_in_actual,
        },
        "time_end_approximate": bool(src_window.get("time_end_approximate", False)),
        "phase_extrapolated": bool(phase_extrapolated),
        "observed_waveform_at_anchor": bool(observed_at_anchor),
        "phase_extrapolation": phase_info,
        "honesty_note": honesty_note,
        "index_request": {
            "start_index": int(start_index),
            "take_count": int(take_count),
            "index_base": "1-based over accepted decimal output digits of the whitened stream (start_index=520 means the 520th accepted digit)",
            "digit_mode": digit_mode,
            "take_from_index": int(start_index),
            "preserve_leading_zeros": True,
        },
        "generation": {
            "output_path": out_path,
            "output_format": "decimal",
            "output_count": int(take_count),
            "digits": digits,
            "output_sha256": out_sha,
            "expand_mode": gen_rep["expand_mode"],
            "white_source_validation": {
                "take_from_index": rs.get("take_from_index"),
                "take_count": rs.get("take_count"),
                "take_index_base": rs.get("take_index_base"),
                "total_accepted_symbols_needed_from_start": rs.get("total_accepted_symbols_needed_from_start"),
                "bytes_consumed": rs.get("bytes_consumed"),
                "bytes_accepted": rs.get("bytes_accepted"),
                "bytes_discarded": rs.get("bytes_discarded"),
                "draws_rejected": rs.get("draws_rejected"),
                "leading_zero_rejections": rs.get("leading_zero_rejections"),
                "empirical_discard_rate": rs.get("empirical_discard_rate"),
            },
            "rejection_bytes_consumed": rs.get("bytes_consumed"),
            "rejection_bytes_discarded": rs.get("bytes_discarded"),
            "whitening": {
                "method": wi.get("algorithm"),
                "domain_sep_ascii": wi.get("domain_sep_ascii"),
                "hash_blocks": wi.get("hash_blocks"),
                "raw_bytes_consumed": wi.get("raw_bytes_consumed"),
                "output_bytes": wi.get("output_bytes"),
                "salt_handling": gen_rep["whitening"]["salt_handling"],
                "salt_value_present": False,
            },
            "purification": {
                "method": gen_rep["purification"]["method"],
                "stats": pur.get("stats"),
                "purified_usable_bytes": pur.get("purified_usable_bytes"),
                "bytes_reserved_for_fusion": pur.get("bytes_reserved_for_fusion"),
            },
        },
        "stage2_internal_report_provenance": {
            "internal_report_sha256": internal_sha,
            "internal_report_deleted_after_aggregation": True,
            "note": "Temporary stage-2 report used to assemble this anniversary report; not retained as a separate deliverable.",
        },
        "salt_policy": "Private 32-byte salt generated with os.urandom in memory for this run only; never written to output or report and never printed. Control/validation salt not used.",
        "raw_observation_content_present": False,
        "private_salt_present": False,
        "protected_artifacts": {
            "checked_after": protected_hashes(),
            "all_unchanged": bool(all(v["unchanged"] for v in protected_hashes().values())),
        },
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    report["_written_files"] = {
        "output": out_path,
        "report": report_path,
        "output_sha256": out_sha,
        "report_sha256": sha256_file(report_path),
    }
    return report


__all__ = [
    "AnchorError",
    "BUILTIN_PULSARS",
    "CATALOG_URLS",
    "equatorial_to_horizontal",
    "gmst_deg_from_mjd",
    "load_catalog",
    "lst_deg_from_mjd",
    "parse_anchor_time",
    "rank_candidates",
    "run_anniversary",
]