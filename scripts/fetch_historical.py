"""
Historical data ingestion for POUkeepQuietSkies.org
====================================================

Loads up to 5 years of ADS-B data for the KPOU area from the OpenSky Network
and writes qualifying flight segments to the local SQLite database.

Two methods are provided:

  Method A — OpenSky REST API  (easy, covers ~30 days for free accounts)
  Method B — OpenSky Impala shell  (covers full history back to 2013)

Usage
-----
  # Method A: last N days via REST API (requires free OpenSky account for > 1hr)
  python scripts/fetch_historical.py --days 30

  # Method B: date range via Impala CSV export
  python scripts/fetch_historical.py --impala path/to/export.csv

  # Load a specific date range via REST API (slow — 1 request per day):
  python scripts/fetch_historical.py --start 2021-01-01 --end 2025-12-31

Impala shell instructions
--------------------------
1. Register a free account at https://opensky-network.org
2. Apply for Impala access at https://opensky-network.org/impala-guide
3. Connect:  ssh -p 2230 YOUR_USER@data.opensky-network.org
4. Run the query below and save as CSV:

  .output /tmp/kpou_5yr.csv
  SELECT icao24, callsign, time, lat, lon, baroaltitude, onground, velocity
  FROM state_vectors_data4
  WHERE lat      BETWEEN 41.5540 AND 41.6990
    AND lon      BETWEEN -73.9808 AND -73.7884
    AND baroaltitude < 1524
    AND onground  = false
    AND time     >= 1577836800   -- 2020-01-01 UTC
  ORDER BY icao24, time;

5. Copy the CSV to your machine and run:
   python scripts/fetch_historical.py --impala /tmp/kpou_5yr.csv
"""

import argparse
import csv
import math
import sys
import time
from datetime import date, timedelta, datetime
from pathlib import Path
from typing import Optional

import requests

# Make sure the project root is on PYTHONPATH when running as a script
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend import config, database

OPENSKY_URL = "https://opensky-network.org/api/states/all"

# ── Geometry ──────────────────────────────────────────────────────────────────

def haversine_sm(lat1, lon1, lat2, lon2):
    R = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl   = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))


def within_zone(lat, lon, alt_m, on_ground):
    if lat is None or lon is None or alt_m is None:
        return False
    if on_ground:
        return False
    if float(alt_m) >= config.ALTITUDE_THRESHOLD_M:
        return False
    return haversine_sm(config.KPOU_LAT, config.KPOU_LON, float(lat), float(lon)) <= config.RADIUS_SM


# ── Segment builder ───────────────────────────────────────────────────────────

class SegmentBuilder:
    """Groups consecutive observations into flight segments."""

    def __init__(self, gap_s: int = config.SEGMENT_GAP_SECONDS):
        self.gap_s  = gap_s
        self.active = {}   # icao24 → dict

    def feed(self, icao24: str, callsign: str | None,
             ts: int, alt_m: float):
        if icao24 in self.active:
            seg = self.active[icao24]
            if ts - seg["last"] > self.gap_s:
                self._close(icao24, seg)
                self.active[icao24] = self._new(icao24, callsign, ts, alt_m)
            else:
                seg["last"]    = ts
                seg["min_alt"] = min(seg["min_alt"], alt_m)
                seg["max_alt"] = max(seg["max_alt"], alt_m)
                if callsign:
                    seg["callsign"] = callsign
        else:
            self.active[icao24] = self._new(icao24, callsign, ts, alt_m)

    def flush(self):
        for icao24, seg in list(self.active.items()):
            self._close(icao24, seg)
        self.active.clear()

    @staticmethod
    def _new(icao24, callsign, ts, alt_m):
        return {"icao24": icao24, "callsign": callsign,
                "start": ts, "last": ts, "min_alt": alt_m, "max_alt": alt_m}

    @staticmethod
    def _close(icao24, seg):
        dur = seg["last"] - seg["start"]
        if dur < 10:
            return
        database.insert_segment(
            icao24     = icao24,
            callsign   = seg["callsign"],
            start_time = seg["start"],
            end_time   = seg["last"],
            min_alt_m  = seg["min_alt"],
            max_alt_m  = seg["max_alt"],
            source     = "historical",
        )
        print(f"  Segment: {icao24} {seg['callsign'] or ''} "
              f"{datetime.utcfromtimestamp(seg['start']).date()} "
              f"{dur/60:.1f} min  alt {seg['min_alt']:.0f}–{seg['max_alt']:.0f} m")


# ── Method A: REST API (one call per day) ─────────────────────────────────────

def _get_token() -> Optional[str]:
    """Fetch an OAuth2 bearer token using client credentials."""
    if not config.OPENSKY_CLIENT_ID or not config.OPENSKY_CLIENT_SECRET:
        return None
    try:
        resp = requests.post(
            config.OPENSKY_TOKEN_URL,
            data={
                "grant_type":    "client_credentials",
                "client_id":     config.OPENSKY_CLIENT_ID,
                "client_secret": config.OPENSKY_CLIENT_SECRET,
            },
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()["access_token"]
    except Exception as exc:
        print(f"  warn: OAuth2 token fetch failed: {exc}")
        return None


def fetch_day_rest(d: date, builder: SegmentBuilder):
    """
    Fetch state vectors every 10 minutes throughout `d` (UTC) from OpenSky REST.
    NOTE: historical REST requires an account; times > 1 hr back need registration.
    """
    token = _get_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    base_ts = int(datetime(d.year, d.month, d.day, 0, 0, 0).timestamp())
    count = 0

    for offset in range(0, 86400, 600):   # every 10 minutes
        ts = base_ts + offset
        params = {
            "time":  ts,
            "lamin": config.BBOX_LAMIN, "lamax": config.BBOX_LAMAX,
            "lomin": config.BBOX_LOMIN, "lomax": config.BBOX_LOMAX,
        }
        try:
            resp = requests.get(OPENSKY_URL, params=params, headers=headers, timeout=20)
            resp.raise_for_status()
            states = resp.json().get("states") or []
        except Exception as exc:
            print(f"    warn: {ts} → {exc}")
            time.sleep(2)
            continue

        for s in states:
            lon, lat, alt_m, on_gnd = s[5], s[6], s[7], s[8]
            if within_zone(lat, lon, alt_m, on_gnd):
                builder.feed(s[0], (s[1] or "").strip() or None, ts, float(alt_m))
                count += 1

        time.sleep(0.5)   # be polite to the API

    return count


# ── Method B: Impala CSV ──────────────────────────────────────────────────────

def ingest_impala_csv(path: str):
    """
    Parse a CSV exported from the OpenSky Impala shell and insert segments.
    Expected columns: icao24, callsign, time, lat, lon, baroaltitude, onground, velocity
    (the column order from the sample query in the docstring above)
    """
    builder = SegmentBuilder()
    rows_in  = 0
    rows_ok  = 0

    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)

        # Normalise header names (Impala may quote or lowercase differently)
        field_map = {h.strip().lower(): h for h in (reader.fieldnames or [])}

        def col(name):
            return field_map.get(name)

        icao_col   = col("icao24")
        cs_col     = col("callsign")
        time_col   = col("time")
        lat_col    = col("lat")
        lon_col    = col("lon")
        alt_col    = col("baroaltitude")
        gnd_col    = col("onground")

        if not all([icao_col, time_col, lat_col, lon_col, alt_col]):
            sys.exit("ERROR: CSV is missing expected columns. Check the Impala query output.")

        for row in reader:
            rows_in += 1
            try:
                lat     = float(row[lat_col])
                lon     = float(row[lon_col])
                alt_m   = float(row[alt_col])
                on_gnd  = str(row.get(gnd_col, "false")).lower() in ("true", "1", "t")
                ts      = int(float(row[time_col]))
                icao24  = row[icao_col].strip()
                cs      = (row.get(cs_col) or "").strip() or None
            except (ValueError, KeyError):
                continue

            if within_zone(lat, lon, alt_m, on_gnd):
                builder.feed(icao24, cs, ts, alt_m)
                rows_ok += 1

            if rows_in % 100_000 == 0:
                print(f"  Processed {rows_in:,} rows, {rows_ok:,} qualifying…")

    builder.flush()
    print(f"\nDone. {rows_in:,} rows read, {rows_ok:,} qualifying observations ingested.")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Ingest historical KPOU flight data")
    parser.add_argument("--impala", metavar="CSV", help="Path to Impala CSV export")
    parser.add_argument("--days",   type=int,  help="Fetch last N days via REST API")
    parser.add_argument("--start",  metavar="YYYY-MM-DD", help="Start date (REST API)")
    parser.add_argument("--end",    metavar="YYYY-MM-DD", help="End date (REST API)")
    args = parser.parse_args()

    database.init_db()

    if args.impala:
        print(f"Ingesting Impala CSV: {args.impala}")
        ingest_impala_csv(args.impala)

    elif args.days or (args.start and args.end):
        if args.days:
            end   = date.today() - timedelta(days=1)
            start = end - timedelta(days=args.days - 1)
        else:
            start = date.fromisoformat(args.start)
            end   = date.fromisoformat(args.end)

        print(
            "\nERROR: OpenSky REST API returns 403 for historical time queries on standard accounts.\n"
            "Historical data access requires researcher/Trino access.\n\n"
            "Your options:\n"
            "  1. Apply for free Trino access at opensky-network.org/data\n"
            "     (researchers, advocacy groups — state your purpose)\n"
            "     Then export a CSV and run:\n"
            "     python scripts/fetch_historical.py --impala your_export.csv\n\n"
            "  2. Your live monitor is already collecting data going forward.\n\n"
            "  3. Purchase bulk data from adsbexchange.com/data (paid).\n"
        )

    else:
        parser.print_help()
        print("\nQuick start:")
        print("  python scripts/fetch_historical.py --days 7     # last 7 days")
        print("  python scripts/fetch_historical.py --impala export.csv")


if __name__ == "__main__":
    main()
