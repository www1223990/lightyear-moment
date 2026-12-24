#!/usr/bin/env python3
"""Download phase4 NMDB NEST real data: refreshed 7d Original (generator baseline),
24h Original (long-term window) and 24h Revised Original (control)."""
from __future__ import annotations
import csv, hashlib, html, json, re, time
from datetime import datetime, timezone
from pathlib import Path
import requests

PHASE4 = Path(__file__).resolve().parents[2]
BASE = PHASE4 / "NMDB" / "historical"
RAW = PHASE4 / "NMDB" / "raw"
for p in (BASE, RAW): p.mkdir(parents=True, exist_ok=True)
URL = "https://www.nmdb.eu/nest/draw_graph.php"
STATIONS = ["OULU", "NAIN", "APTY"]
PROVIDERS = {
    "OULU": "Oulu (Sodankyla Geophysical Observatory, University of Oulu, Finland)",
    "NAIN": "Nain (University of Delaware Dept. of Physics and Astronomy / Bartol Research Institute, USA)",
    "APTY": "Apatity (Polar Geophysical Institute, Apatity, Murmansk Region, Russia)",
}
REQUESTS = [
    # label, table code, table name, start, end, filename suffix
    ("7d_original", "ori", "Original", ("2026", "12", "17", "03", "00"), ("2026", "12", "24", "03", "00"), "7d_original"),
    ("24h_original", "ori", "Original", ("2026", "12", "23", "03", "00"), ("2026", "12", "24", "03", "00"), "24h_original"),
    ("24h_revised_original", "revori", "Revised Original", ("2026", "12", "23", "03", "00"), ("2026", "12", "24", "03", "00"), "24h_revised_original"),
]


def parse_pre(page: str):
    m = re.search(r"<pre[^>]*>(.*?)</pre>", page, re.S | re.I)
    if not m:
        raise ValueError("no <pre> block in NEST response")
    text = html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))
    meta, rows = [], []
    for line in text.splitlines():
        s = line.strip()
        if not s: continue
        if s.startswith("#"): meta.append(s); continue
        if s.lower().startswith("start_date_time"): meta.append("# column header: " + s); continue
        m2 = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2});\s*([-+0-9.eE]+)$", s)
        if not m2:
            raise ValueError(f"unparseable line: {s!r}")
        rows.append((m2.group(1), m2.group(2)))
    return text, meta, rows


def fetch_one(st: str, label: str, tab: str, start, end, suffix: str):
    params = {"formchk": "1", "stations[]": st, "output": "ascii", "tabchoice": tab,
              "dtype": "uncorrected", "date_choice": "bydate",
              "start_year": start[0], "start_month": start[1], "start_day": start[2], "start_hour": start[3], "start_min": start[4],
              "end_year": end[0], "end_month": end[1], "end_day": end[2], "end_hour": end[3], "end_min": end[4], "yunits": "0"}
    last = None
    for attempt in range(1, 4):
        try:
            t0 = datetime.now(timezone.utc)
            r = requests.get(URL, params=params, timeout=180,
                             headers={"User-Agent": "Mozilla/5.0 phase4-nmdb-fetch"})
            if r.status_code == 200 and "<pre" in r.text.lower():
                break
            last = f"HTTP {r.status_code}, {len(r.text)} bytes"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(4 * attempt)
    else:
        return {"station": st, "label": label, "ok": False, "error": last}
    fetched = datetime.now(timezone.utc)
    raw_path = RAW / f"{st}_{suffix}.html"
    raw_path.write_text(r.text, encoding="utf-8")
    text, meta_lines, rows = parse_pre(r.text)
    csv_path = BASE / f"{st}_{suffix}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["timestamp_utc", "countrate_counts_per_s"]); w.writerows(rows)
    dts = [datetime.strptime(t, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc) for t, _ in rows]
    expected = int((dts[-1] - dts[0]).total_seconds() // 60) + 1 if len(dts) > 1 else len(dts)
    gaps = []
    for a, b in zip(dts, dts[1:]):
        if (b - a).total_seconds() != 60:
            gaps.append({"after_utc": a.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "before_utc": b.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "missing_minutes": int((b - a).total_seconds() // 60) - 1})
    meta = {
        "station": st, "provider": PROVIDERS[st], "table": label, "table_code": tab, "dtype": "uncorrected",
        "product_class": "NMDB NEST 1-minute countrate; Original may still undergo real-time QC per NMDB help; not raw particle pulses",
        "window_utc": [f"{start[0]}-{start[1]}-{start[2]}T{start[3]}:{start[4]}:00Z",
                       f"{end[0]}-{end[1]}-{end[2]}T{end[3]}:{end[4]}:00Z"],
        "source_url": r.url, "fetched_utc": fetched.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fetch_latency_after_latest_observation_s": round((fetched - dts[-1]).total_seconds(), 3) if dts else None,
        "raw_file": str(raw_path.relative_to(PHASE4)), "raw_sha256": hashlib.sha256(r.content).hexdigest(),
        "csv_file": str(csv_path.relative_to(PHASE4)), "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
        "rows": len(rows),
        "first_timestamp_utc": rows[0][0].replace(" ", "T") + "Z" if rows else None,
        "last_timestamp_utc": rows[-1][0].replace(" ", "T") + "Z" if rows else None,
        "expected_minutes_between_endpoints": expected,
        "missing_minutes_between_endpoints": expected - len(rows),
        "gaps_count_between_endpoints": len(gaps),
        "gaps": gaps[:200],
        "header_lines": [l.lstrip("# ").rstrip() for l in meta_lines],
        "request_headers_note": "public NEST ASCII, no account/login",
    }
    (BASE / f"{st}_{suffix}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(st, label, "rows", len(rows), "missing", expected - len(rows), "gaps", len(gaps), "last", meta["last_timestamp_utc"],
          "fetch_delay_s", meta["fetch_latency_after_latest_observation_s"], flush=True)
    return {"station": st, "label": label, "ok": True, "rows": len(rows), "missing": expected - len(rows),
            "gaps": len(gaps), "first": meta["first_timestamp_utc"], "last": meta["last_timestamp_utc"],
            "fetch_delay_s": meta["fetch_latency_after_latest_observation_s"]}


def main():
    index = []
    for st in STATIONS:
        for label, tab, _, start, end, suffix in REQUESTS:
            index.append(fetch_one(st, label, tab, start, end, suffix))
    (BASE / "phase4_download_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WROTE", BASE / "phase4_download_index.json")


if __name__ == "__main__":
    main()