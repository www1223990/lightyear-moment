"""Parse all downloaded IceCube ODF samples and write auditable dataset stats.

All numbers in the resulting JSON/CSV come from real downloaded files under
``icecube_random/raw`` parsed by ``odf_parser.py`` (port of official odf_tools).
No data is synthesized, filtered, or modified.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
from odf_parser import iter_events, read_geometry  # noqa: E402

RAW = ROOT / "raw"
OUT = ROOT / "output"
OUT.mkdir(parents=True, exist_ok=True)

OBSERVATION_FILES = [
    {
        "label": "test_data_IC59_run_115150",
        "path": RAW / "test-data/Level1_IC59_data_Run00115150_Part00000000.odf.gz",
        "archive": "https://icecube.umd.edu/PublicData/data/test-data.tgz",
        "note": "Level1 IC59 sample bundled in official test-data.tgz",
    },
    {
        "label": "LargeNChSample_122252",
        "path": RAW / "LargeNChSample_122252.odf.gz",
        "archive": "https://icecube.umd.edu/PublicData/data/LargeNChSample_122252.odf.gz",
        "note": "Official Large NChannel sample from 2013-04-27",
    },
    {
        "label": "neutrinos_run_121585",
        "path": RAW / "neutrinos_run_121585.odf.gz",
        "archive": "https://icecube.umd.edu/PublicData/data/neutrinos_run_121585.odf.gz",
        "note": "Official neutrino-enriched sample from 2013-01-10 (local South Pole date)",
    },
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def describe_array(a: np.ndarray) -> dict[str, Any]:
    if a.size == 0:
        return {"count": 0}
    qs = np.percentile(a, [0.01, 0.1, 1, 50, 99, 99.9, 99.99]).tolist()
    return {
        "count": int(a.size),
        "min": float(np.min(a)),
        "max": float(np.max(a)),
        "mean": float(np.mean(a)),
        "std": float(np.std(a)),
        "median": float(np.median(a)),
        "p0_01": float(qs[0]),
        "p0_1": float(qs[1]),
        "p1": float(qs[2]),
        "p50": float(qs[3]),
        "p99": float(qs[4]),
        "p99_9": float(qs[5]),
        "p99_99": float(qs[6]),
        "nonfinite": int(np.count_nonzero(~np.isfinite(a))),
    }


def main() -> int:
    t_start = time.time()
    geometry_path = RAW / "test-data/geometry.odf"
    geo = read_geometry(geometry_path)
    geo_xyz = np.array(list(geo.values()), dtype=float)
    geometry_summary = {
        "file": str(geometry_path.relative_to(ROOT)),
        "size_bytes": geometry_path.stat().st_size,
        "sha256": sha256_file(geometry_path),
        "dom_records": len(geo),
        "unique_strings": len({k[0] for k in geo}),
        "x_range_m": [float(geo_xyz[:, 0].min()), float(geo_xyz[:, 0].max())],
        "y_range_m": [float(geo_xyz[:, 1].min()), float(geo_xyz[:, 1].max())],
        "z_range_m": [float(geo_xyz[:, 2].min()), float(geo_xyz[:, 2].max())],
        "note": (
            "Geometry file describes DOM (string, om) -> x,y,z in metres. "
            "Observed DOM counts for each observation file below are counted as distinct "
            "quantized hit coordinates (0.01 m) because detector geometry changed across years "
            "and the 2013 hit coordinates do not all coincide with this test-data geometry file."),
    }

    files_summary: list[dict[str, Any]] = []
    dom_rows: list[dict[str, Any]] = []
    sample_rows: list[dict[str, Any]] = []
    overall_min_dt = None
    overall_max_dt = None
    total_events = 0
    total_hits = 0
    total_doms_seen_union: set[tuple[float, float, float]] = set()

    for item in OBSERVATION_FILES:
        label = item["label"]
        path = item["path"]
        t0 = time.time()
        q_list: list[float] = []
        t_list: list[float] = []
        dom_stats: dict[tuple[float, float, float], list[float]] = defaultdict(
            lambda: [0, 0.0, 0.0, 0.0, 0.0])  # n, sumq, sumq2, sumt, sumt2
        coords_set: set[tuple[float, float, float]] = set()
        run_ids: set[int] = set()
        years: set[int] = set()
        trigger_names: set[str] = set()
        n_events = 0
        n_hits = 0
        min_dt = None
        max_dt = None
        event_length_min = None
        event_length_max = None
        first_ticks = None
        last_ticks = None
        min_start_key = None
        max_start_key = None
        sample_count = 0
        sample_target = 10

        for ev in iter_events(path):
            n_events += 1
            run_ids.add(ev.run_id)
            years.add(ev.year)
            dt = ev.start_utc
            if min_dt is None or dt < min_dt:
                min_dt = dt
            if max_dt is None or dt > max_dt:
                max_dt = dt
            key_t = (ev.year, ev.start_time_ticks)
            if min_start_key is None or key_t < min_start_key:
                min_start_key = key_t
                first_ticks = ev.start_time_ticks
            if max_start_key is None or key_t > max_start_key:
                max_start_key = key_t
                last_ticks = ev.start_time_ticks
            if event_length_min is None or ev.event_length < event_length_min:
                event_length_min = ev.event_length
            if event_length_max is None or ev.event_length > event_length_max:
                event_length_max = ev.event_length
            for trig in ev.triggers:
                trigger_names.add(trig[1])
            nh = len(ev.hits)
            if nh:
                # direct access to hit tuples from parser
                for j, hit in enumerate(ev.hits):
                    q, tt, x, y, z = hit
                    q_list.append(q)
                    t_list.append(tt)
                    ck = (round(x, 2), round(y, 2), round(z, 2))
                    coords_set.add(ck)
                    st = dom_stats[ck]
                    st[0] += 1
                    st[1] += q
                    st[2] += q * q
                    st[3] += tt
                    st[4] += tt * tt
                    if sample_count < sample_target:
                        sample_rows.append({
                            "file_label": label,
                            "source_file": path.name,
                            "event_index": ev.source_index,
                            "hit_index_in_event": j,
                            "global_hit_index": n_hits + j,
                            "run_id": ev.run_id,
                            "year": ev.year,
                            "event_start_utc": dt.isoformat().replace("+00:00", "Z"),
                            "q_pe": repr(q),
                            "t_ns": repr(tt),
                            "x_m": repr(x),
                            "y_m": repr(y),
                            "z_m": repr(z),
                        })
                        sample_count += 1
                n_hits += nh
        q_arr = np.asarray(q_list, dtype=np.float64)
        t_arr = np.asarray(t_list, dtype=np.float64)
        q_desc = describe_array(q_arr)
        t_desc = describe_array(t_arr)

        per_dom_summaries = []
        for ck, st in dom_stats.items():
            n, sq, sq2, stt, stt2 = st
            if n <= 0:
                continue
            q_mean = sq / n
            q_var = max(0.0, sq2 / n - q_mean * q_mean)
            t_mean = stt / n
            t_var = max(0.0, stt2 / n - t_mean * t_mean)
            rec = {
                "file_label": label,
                "x_m": ck[0], "y_m": ck[1], "z_m": ck[2],
                "hits": int(n),
                "q_mean_pe": q_mean,
                "q_std_pe": math.sqrt(q_var),
                "t_mean_ns": t_mean,
                "t_std_ns": math.sqrt(t_var),
            }
            per_dom_summaries.append(rec)
        per_dom_summaries.sort(key=lambda r: (-r["hits"], r["x_m"], r["y_m"], r["z_m"]))
        dom_rows.extend(per_dom_summaries)

        top_dom = per_dom_summaries[:10]
        doms_ge_100 = [r for r in per_dom_summaries if r["hits"] >= 100]
        q_means_ge_100 = [r["q_mean_pe"] for r in doms_ge_100]
        t_stds_ge_100 = [r["t_std_ns"] for r in doms_ge_100]

        rec = {
            "label": label,
            "file": str(path.relative_to(ROOT)),
            "archive_url": item["archive"],
            "note": item["note"],
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "format": "IceCube ODF stream, gzip-compressed" if path.suffix == ".gz" else "IceCube ODF",
            "events": n_events,
            "hits": n_hits,
            "dom_count_distinct_hit_coords": len(coords_set),
            "run_ids": sorted(run_ids),
            "years": sorted(years),
            "event_start_utc_min": min_dt.isoformat().replace("+00:00", "Z") if min_dt else None,
            "event_start_utc_max": max_dt.isoformat().replace("+00:00", "Z") if max_dt else None,
            "first_event_start_time_ticks": first_ticks,
            "last_event_start_time_ticks": last_ticks,
            "time_span_seconds_from_event_starts": (
                float((max_dt - min_dt).total_seconds()) if min_dt and max_dt else None),
            "event_length_units": "microseconds per official PublicData page",
            "event_length_min": event_length_min,
            "event_length_max": event_length_max,
            "trigger_names_seen": sorted(trigger_names),
            "q": q_desc,
            "t": t_desc,
            "anomaly_counts": {
                "q_le_0": int(np.count_nonzero(q_arr <= 0)),
                "q_lt_0": int(np.count_nonzero(q_arr < 0)),
                "q_gt_100": int(np.count_nonzero(q_arr > 100)),
                "q_gt_400": int(np.count_nonzero(q_arr > 400)),
                "t_lt_0": int(np.count_nonzero(t_arr < 0)),
                "t_gt_1e6_ns": int(np.count_nonzero(t_arr > 1e6)),
                "nonfinite_q": int(np.count_nonzero(~np.isfinite(q_arr))),
                "nonfinite_t": int(np.count_nonzero(~np.isfinite(t_arr))),
            },
            "dom_summary": {
                "dom_records": len(per_dom_summaries),
                "doms_with_ge_100_hits": len(doms_ge_100),
                "top_10_doms": top_dom,
                "q_mean_pe_across_doms_ge_100": {
                    "min": min(q_means_ge_100) if q_means_ge_100 else None,
                    "max": max(q_means_ge_100) if q_means_ge_100 else None,
                    "spread": (max(q_means_ge_100) - min(q_means_ge_100)) if q_means_ge_100 else None,
                },
                "t_std_ns_across_doms_ge_100": {
                    "min": min(t_stds_ge_100) if t_stds_ge_100 else None,
                    "max": max(t_stds_ge_100) if t_stds_ge_100 else None,
                },
            },
            "parse_elapsed_sec": round(time.time() - t0, 2),
        }
        files_summary.append(rec)
        total_events += n_events
        total_hits += n_hits
        total_doms_seen_union |= coords_set
        if min_dt and (overall_min_dt is None or min_dt < overall_min_dt):
            overall_min_dt = min_dt
        if max_dt and (overall_max_dt is None or max_dt > overall_max_dt):
            overall_max_dt = max_dt
        print(f"{label}: events={n_events} hits={n_hits} doms={len(coords_set)} "
              f"q=[{q_desc['min']:.4g},{q_desc['max']:.4g}] t=[{t_desc['min']:.4g},{t_desc['max']:.4g}] "
              f"({time.time()-t0:.1f}s)")

    summary = {
        "schema": "icecube-random.parsed_summary/v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_classification": {
            "is_real_icecube_observation": True,
            "is_dom_photoelectron_record": True,
            "record_type": (
                "Calibrated, triggered, filtered IceCube DOM hit records in official Open Data "
                "Format (ODF): per-hit photoelectron charge q, arrival time t, and DOM position x,y,z. "
                "ODF is NOT raw uncalibrated PMT voltage waveform and NOT timing residuals."),
            "processing_level": (
                "Calibrated + triggered + filtered event stream, without physics reconstructions "
                "(per IceCube Public Data Project description). Not a reconstructed neutrino catalog."),
            "source_url": "https://icecube.umd.edu/PublicData/",
            "odf_format_verified_from_official_source": "https://icecube.umd.edu/PublicData/data/odf_tools.tgz",
        },
        "parser": {
            "implementation": "code/odf_parser.py",
            "reference": "official odf_tools/odf-tarball/python/{fileio.py,encoder.py,event.py,event_time.py,geo_reader.py}",
            "integer_encoding": "big-endian unsigned: 4-byte runID/year/nchar, 8-byte startTime/ntriggers/nhits",
            "float_encoding": (
                "Official custom 8-byte encoding: sign(1 bit) + biased exponent(11 bits, bias 1023) + "
                "mantissa(52 bits); value = sign * (mantissa/1e15) * 2**(exponent-1023). "
                "This is NOT IEEE-754 binary64; decode was taken from official encoder.py."),
            "event_time": "year + startTime ticks; 1 tick = 0.1 ns (1e-10 s) since Jan 1 of year (UTC)",
            "hit_tuple": "(q, t, x, y, z); q in photo-electrons, t in ns relative to event, x/y/z in metres",
            "official_tools_modified": False,
            "porting_notes": "tools/odf_tools/PORTING_NOTES.md",
        },
        "files": files_summary,
        "totals": {
            "observation_files": len(files_summary),
            "geometry_files": 1,
            "events": total_events,
            "hits": total_hits,
            "distinct_dom_coords_union_all_files": len(total_doms_seen_union),
            "event_start_utc_min": overall_min_dt.isoformat().replace("+00:00", "Z") if overall_min_dt else None,
            "event_start_utc_max": overall_max_dt.isoformat().replace("+00:00", "Z") if overall_max_dt else None,
            "time_span_seconds_between_earliest_and_latest_event": (
                float((overall_max_dt - overall_min_dt).total_seconds()) if overall_min_dt and overall_max_dt else None),
        },
        "geometry": geometry_summary,
        "samples_csv": "output/q_t_samples.csv",
        "per_dom_csv": "output/per_dom_stats.csv",
        "totals_note": (
            "DOM count is counted as distinct hit coordinates quantized to 0.01 m because hit x/y/z "
            "already carry the DOM position and detector geometry differs between 2010 and 2013 samples."),
        "elapsed_sec": round(time.time() - t_start, 2),
    }

    (OUT / "parsed_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    with open(OUT / "dataset_stats.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["file_label", "file", "size_bytes", "sha256", "events", "hits",
                    "dom_count_distinct_hit_coords", "q_min", "q_max", "q_mean", "q_median",
                    "q_p99", "q_p99_9", "t_min_ns", "t_max_ns", "t_mean_ns", "t_median_ns",
                    "t_p99_ns", "t_p99_9_ns", "start_utc_min", "start_utc_max", "years", "run_ids"])
        for r in files_summary:
            w.writerow([r["label"], r["file"], r["size_bytes"], r["sha256"], r["events"], r["hits"],
                        r["dom_count_distinct_hit_coords"],
                        r["q"]["min"], r["q"]["max"], r["q"]["mean"], r["q"]["median"],
                        r["q"]["p99"], r["q"]["p99_9"],
                        r["t"]["min"], r["t"]["max"], r["t"]["mean"], r["t"]["median"],
                        r["t"]["p99"], r["t"]["p99_9"],
                        r["event_start_utc_min"], r["event_start_utc_max"],
                        ";".join(map(str, r["years"])), ";".join(map(str, r["run_ids"]))])

    with open(OUT / "per_dom_stats.csv", "w", newline="", encoding="utf-8") as f:
        fields = ["file_label", "x_m", "y_m", "z_m", "hits", "q_mean_pe", "q_std_pe",
                  "t_mean_ns", "t_std_ns"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in dom_rows:
            w.writerow(r)

    with open(OUT / "q_t_samples.csv", "w", newline="", encoding="utf-8") as f:
        fields = ["file_label", "source_file", "event_index", "hit_index_in_event", "global_hit_index", "run_id", "year",
                  "event_start_utc", "q_pe", "t_ns", "x_m", "y_m", "z_m"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in sample_rows:
            w.writerow(r)

    (OUT / "geometry_summary.json").write_text(
        json.dumps(geometry_summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Download metadata for all raw artifacts
    downloads = []
    for name, url in [
        ("test-data.tgz", "https://icecube.umd.edu/PublicData/data/test-data.tgz"),
        ("odf_tools.tgz", "https://icecube.umd.edu/PublicData/data/odf_tools.tgz"),
        ("LargeNChSample_122252.odf.gz", "https://icecube.umd.edu/PublicData/data/LargeNChSample_122252.odf.gz"),
        ("neutrinos_run_121585.odf.gz", "https://icecube.umd.edu/PublicData/data/neutrinos_run_121585.odf.gz"),
    ]:
        p = RAW / name
        downloads.append({"file": f"raw/{name}", "url": url, "size_bytes": p.stat().st_size,
                          "sha256": sha256_file(p)})
    (OUT / "download_metadata.json").write_text(json.dumps({
        "retrieved_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_portal": "https://icecube.umd.edu/PublicData/",
        "downloads": downloads,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done in {time.time()-t_start:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())