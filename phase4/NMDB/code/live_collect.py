#!/usr/bin/env python3
"""Phase 4 NMDB realtime.txt long-running collector (resumable, de-duplicated).

Classification rules (strictly separated):
  * baseline: the complete rolling-hour snapshot captured at the first launch.
    Every baseline row is marked origin='baseline' and treated as historical.
  * new: rows whose observation timestamp is strictly later than run_start_utc
    AND has never been seen before (baseline or new). Only these are appended
    to new/<STA>.csv.
  * repeated_old: rows downloaded again that are already in baseline/new or
    whose timestamp <= run_start_utc. Counted in polling_log, never appended.

No interpolation, no station concatenation, UTC timestamps everywhere.
State is written atomically after every poll so restarts reuse the same baseline
and dedupe sets instead of re-seeding or re-ingesting old rows.
"""
from __future__ import annotations
import argparse, csv, gzip, hashlib, json, os, signal, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

PHASE4 = Path(__file__).resolve().parents[2]
LIVE = PHASE4 / "NMDB" / "live"
RAW = LIVE / "raw"
BASE = LIVE / "baseline"
NEW = LIVE / "new"
STATE_PATH = LIVE / "live_state.json"
URL = "https://www.nmdb.eu/rt/realtime.txt"
STATIONS = ["OULU", "NAIN", "APTY"]
NEW_FIELDS = ["timestamp_utc", "countrate_counts_per_s", "origin", "first_seen_request_utc",
              "first_seen_poll_index", "session_id", "observation_age_s"]
BASE_FIELDS = ["timestamp_utc", "countrate_counts_per_s", "origin", "baseline_captured_utc", "observation_age_s"]
LOG_FIELDS = [
    "poll_index_global", "session_id", "poll_index_session", "scheduled_utc", "request_started_utc",
    "request_finished_utc", "http_status", "latency_s", "bytes", "sha256", "raw_file", "total_rows",
    "malformed_lines", "OULU_rows_in_file", "OULU_old_rows_in_file", "OULU_new_unique_rows",
    "OULU_latest_observation_utc", "NAIN_rows_in_file", "NAIN_old_rows_in_file", "NAIN_new_unique_rows",
    "NAIN_latest_observation_utc", "APTY_rows_in_file", "APTY_old_rows_in_file", "APTY_new_unique_rows",
    "APTY_latest_observation_utc", "error",
]

_STOP = False


def _handler(signum, frame):
    global _STOP
    _STOP = True


signal.signal(signal.SIGTERM, _handler)
signal.signal(signal.SIGINT, _handler)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> datetime:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_realtime(text: str):
    rows, malformed = [], 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(";")
        if len(parts) < 3:
            malformed += 1; continue
        try:
            ts = datetime.strptime(parts[0].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            station = parts[1].strip()
            rate = float(parts[2].strip())
        except ValueError:
            malformed += 1; continue
        if rate != rate:  # NaN
            malformed += 1; continue
        rows.append((ts, station, rate))
    return rows, malformed


def load_state():
    if STATE_PATH.exists():
        st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        st["seen_baseline"] = {s: set(st["seen_baseline"].get(s, [])) for s in STATIONS}
        st["seen_new"] = {s: set(st["seen_new"].get(s, [])) for s in STATIONS}
        return st
    return None


def save_state(st: dict):
    out = dict(st)
    out["seen_baseline"] = {s: sorted(st["seen_baseline"].get(s, [])) for s in STATIONS}
    out["seen_new"] = {s: sorted(st["seen_new"].get(s, [])) for s in STATIONS}
    out["updated_utc"] = iso_z(datetime.now(timezone.utc))
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def ensure_dirs():
    for p in (LIVE, RAW, BASE, NEW):
        p.mkdir(parents=True, exist_ok=True)


def write_baseline(st: dict, req_start: datetime, rows: list, raw_bytes: bytes, raw_name: str):
    by_station = {s: {} for s in STATIONS}
    for ts, station, rate in rows:
        if station in by_station:
            by_station[station][ts] = rate  # latest reported value per timestamp
    stamp = req_start.strftime("%Y%m%dT%H%M%SZ")
    (BASE / f"realtime_baseline_{stamp}.txt").write_bytes(raw_bytes)
    for s in STATIONS:
        items = sorted(by_station[s].items())
        with (BASE / f"{s}.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=BASE_FIELDS)
            w.writeheader()
            for ts, rate in items:
                w.writerow({"timestamp_utc": iso_z(ts), "countrate_counts_per_s": rate, "origin": "baseline",
                            "baseline_captured_utc": iso_z(req_start),
                            "observation_age_s": round((req_start - ts).total_seconds(), 3)})
        st["seen_baseline"][s] = {iso_z(ts) for ts in by_station[s]}
        st["baseline"][s] = {
            "rows": len(items),
            "first_timestamp_utc": iso_z(items[0][0]) if items else None,
            "last_timestamp_utc": iso_z(items[-1][0]) if items else None,
            "latest_observation_age_s": round((req_start - items[-1][0]).total_seconds(), 3) if items else None,
        }
    st["baseline_captured_utc"] = iso_z(req_start)
    st["baseline_raw_file"] = f"NMDB/live/baseline/realtime_baseline_{stamp}.txt"
    # new CSVs start empty
    for s in STATIONS:
        p = NEW / f"{s}.csv"
        if not p.exists():
            with p.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=NEW_FIELDS).writeheader()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration-minutes", type=float, default=30.0)
    ap.add_argument("--interval-seconds", type=int, default=30)
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--fresh", action="store_true", help="archive old live_state/live dirs under archive_<stamp> and start new")
    args = ap.parse_args()
    ensure_dirs()
    if args.fresh and STATE_PATH.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        arc = LIVE / f"archive_{stamp}"
        arc.mkdir(parents=True, exist_ok=True)
        for p in [STATE_PATH, LIVE / "polling_log.csv"]:
            if p.exists():
                p.rename(arc / p.name)
        for d in (BASE, NEW, RAW):
            if d.exists() and any(d.iterdir()):
                d.rename(arc / d.name); d.mkdir(exist_ok=True)
    session_id = args.session_id or datetime.now(timezone.utc).strftime("S%Y%m%dT%H%M%SZ")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    st = load_state()
    first_launch = st is None
    if first_launch:
        st = {
            "state_version": 4, "run_start_utc": iso_z(now), "created_utc": iso_z(now),
            "polls_completed_total": 0, "baseline_captured_utc": None, "baseline": {},
            "seen_baseline": {s: set() for s in STATIONS}, "seen_new": {s: set() for s in STATIONS},
            "sessions": [], "interval_seconds": args.interval_seconds,
            "note": "baseline = rolling-hour snapshot at first launch (historical); new = obs timestamp > run_start_utc and unseen; old repeats never appended",
        }
    run_start = parse_utc(st["run_start_utc"])
    poll_log_path = LIVE / "polling_log.csv"
    if not poll_log_path.exists():
        with poll_log_path.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=LOG_FIELDS).writeheader()
    session_rec = {"session_id": session_id, "started_utc": iso_z(now), "duration_minutes_target": args.duration_minutes,
                   "interval_seconds": args.interval_seconds, "polls_completed": 0, "http_200": 0,
                   "new_rows": {s: 0 for s in STATIONS}, "old_rows_downloaded": {s: 0 for s in STATIONS},
                   "first_new_timestamp_utc": {s: None for s in STATIONS},
                   "last_new_timestamp_utc": {s: None for s in STATIONS}}
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 NMDB-phase4-long-monitor"
    start_wall = time.monotonic()
    deadline = start_wall + args.duration_minutes * 60.0
    poll_i_session = 0
    # Poll immediately; first successful response creates the baseline. If baseline exists, first poll is also a normal incremental poll.
    next_due = start_wall
    while not _STOP:
        now_mono = time.monotonic()
        if now_mono >= deadline:
            break
        if now_mono < next_due:
            time.sleep(min(next_due - now_mono, 0.5))
            continue
        scheduled = datetime.now(timezone.utc).replace(microsecond=0)
        req_start = datetime.now(timezone.utc)
        rec = {k: "" for k in LOG_FIELDS}
        gi = int(st["polls_completed_total"])
        rec.update({"poll_index_global": gi, "session_id": session_id, "poll_index_session": poll_i_session,
                    "scheduled_utc": iso_z(scheduled), "request_started_utc": iso_z(req_start)})
        try:
            r = session.get(URL, timeout=20)
            finish = datetime.now(timezone.utc)
            rec["http_status"] = r.status_code; rec["bytes"] = len(r.content)
            rec["latency_s"] = round((finish - req_start).total_seconds(), 3)
            rec["sha256"] = hashlib.sha256(r.content).hexdigest()
            stamp = req_start.strftime("%Y%m%dT%H%M%SZ")
            raw_path = RAW / f"poll_g{gi:05d}_{stamp}.txt.gz"
            raw_path.write_bytes(gzip.compress(r.content, compresslevel=6))
            rec["raw_file"] = str(raw_path.relative_to(PHASE4))
            if r.status_code != 200:
                rec["error"] = f"HTTP {r.status_code}"
            else:
                rows, malformed = parse_realtime(r.text)
                rec["total_rows"] = len(rows); rec["malformed_lines"] = malformed
                if malformed:
                    rec["error"] = f"malformed_lines={malformed}"
                by_station = {s: {} for s in STATIONS}
                for ts, station, rate in rows:
                    if station in by_station:
                        by_station[station][ts] = rate
                if first_launch and st.get("baseline_captured_utc") is None:
                    write_baseline(st, req_start, rows, r.content, raw_path.name)
                    st["baseline_captured_utc"] = iso_z(req_start)
                for s in STATIONS:
                    items = sorted(by_station[s].items())
                    latest = items[-1][0] if items else None
                    rec[f"{s}_rows_in_file"] = len(items)
                    rec[f"{s}_latest_observation_utc"] = iso_z(latest) if latest else ""
                    seen_all = st["seen_baseline"][s] | st["seen_new"][s]
                    new_items = [(ts, rate) for ts, rate in items if ts > run_start and iso_z(ts) not in seen_all]
                    old_count = len(items) - len(new_items)
                    rec[f"{s}_old_rows_in_file"] = old_count
                    rec[f"{s}_new_unique_rows"] = len(new_items)
                    if new_items:
                        with (NEW / f"{s}.csv").open("a", newline="", encoding="utf-8") as f:
                            w = csv.DictWriter(f, fieldnames=NEW_FIELDS)
                            for ts, rate in new_items:
                                w.writerow({"timestamp_utc": iso_z(ts), "countrate_counts_per_s": rate, "origin": "new",
                                            "first_seen_request_utc": iso_z(req_start), "first_seen_poll_index": gi,
                                            "session_id": session_id,
                                            "observation_age_s": round((req_start - ts).total_seconds(), 3)})
                        for ts, _ in new_items:
                            st["seen_new"][s].add(iso_z(ts))
                        session_rec["new_rows"][s] += len(new_items)
                        if session_rec["first_new_timestamp_utc"][s] is None:
                            session_rec["first_new_timestamp_utc"][s] = iso_z(new_items[0][0])
                        session_rec["last_new_timestamp_utc"][s] = iso_z(new_items[-1][0])
                    session_rec["old_rows_downloaded"][s] += old_count
        except Exception as e:
            rec["latency_s"] = round((datetime.now(timezone.utc) - req_start).total_seconds(), 3)
            rec["error"] = f"{type(e).__name__}: {e}"
            rec["http_status"] = "ERROR"
        rec["request_finished_utc"] = iso_z(datetime.now(timezone.utc))
        with poll_log_path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=LOG_FIELDS).writerow(rec)
        st["polls_completed_total"] = gi + 1
        poll_i_session += 1
        session_rec["polls_completed"] = poll_i_session
        if str(rec["http_status"]) == "200":
            session_rec["http_200"] += 1
        save_state(st)
        print(json.dumps({k: rec[k] for k in ["poll_index_global", "request_started_utc", "http_status", "latency_s",
                                               "OULU_new_unique_rows", "NAIN_new_unique_rows", "APTY_new_unique_rows",
                                               "OULU_latest_observation_utc", "NAIN_latest_observation_utc",
                                               "APTY_latest_observation_utc", "error"]}, ensure_ascii=False), flush=True)
        first_launch = False
        next_due = time.monotonic() + args.interval_seconds
    session_rec["ended_utc"] = iso_z(datetime.now(timezone.utc))
    session_rec["actual_duration_seconds"] = round(time.monotonic() - start_wall, 3)
    session_rec["stopped_by_signal"] = bool(_STOP)
    st["sessions"].append(session_rec)
    save_state(st)
    summary = {
        "run_start_utc": st["run_start_utc"], "baseline_captured_utc": st["baseline_captured_utc"],
        "polls_completed_total": st["polls_completed_total"], "sessions": len(st["sessions"]),
        "session": session_rec, "baseline": st["baseline"],
        "new_rows_total": {s: len(st["seen_new"][s]) for s in STATIONS},
    }
    (LIVE / "last_session_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SESSION_DONE", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()