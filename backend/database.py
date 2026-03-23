"""
SQLite helpers for kpou-tracker.

Schema
------
flight_segments  – one row per continuous qualifying pass (below 5k ft, within 5 sm)
daily_stats      – pre-aggregated minutes/flights per calendar day
fetch_log        – record of every OpenSky poll (for health monitoring)
"""

import os
import sqlite3
from contextlib import contextmanager

from backend.config import DB_PATH


# ── Connection ────────────────────────────────────────────────────────────────

@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── Schema ────────────────────────────────────────────────────────────────────

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS flight_segments (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                icao24      TEXT    NOT NULL,
                callsign    TEXT,
                start_time  INTEGER NOT NULL,   -- unix epoch (UTC)
                end_time    INTEGER NOT NULL,   -- unix epoch (UTC)
                min_alt_m   REAL,               -- lowest altitude seen (metres)
                max_alt_m   REAL,               -- highest altitude seen (metres)
                source      TEXT DEFAULT 'live' -- 'live' | 'historical'
            );

            CREATE INDEX IF NOT EXISTS idx_seg_start  ON flight_segments(start_time);
            CREATE INDEX IF NOT EXISTS idx_seg_icao24 ON flight_segments(icao24);

            CREATE TABLE IF NOT EXISTS daily_stats (
                date            TEXT PRIMARY KEY,  -- YYYY-MM-DD  (UTC)
                minutes_below   REAL    DEFAULT 0,
                flight_count    INTEGER DEFAULT 0,
                unique_aircraft INTEGER DEFAULT 0,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS fetch_log (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                fetched_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
                aircraft_total   INTEGER,
                qualifying_count INTEGER,
                error            TEXT
            );
        """)


# ── Write helpers ─────────────────────────────────────────────────────────────

def insert_segment(icao24: str, callsign: str | None,
                   start_time: int, end_time: int,
                   min_alt_m: float | None, max_alt_m: float | None,
                   source: str = "live"):
    """Insert a completed flight segment and refresh the affected daily stats."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO flight_segments "
            "(icao24, callsign, start_time, end_time, min_alt_m, max_alt_m, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (icao24, callsign, start_time, end_time, min_alt_m, max_alt_m, source),
        )
    _refresh_daily(start_time)
    if end_time != start_time:
        _refresh_daily(end_time)


def log_fetch(aircraft_total: int, qualifying_count: int, error: str | None = None):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO fetch_log (aircraft_total, qualifying_count, error) VALUES (?,?,?)",
            (aircraft_total, qualifying_count, error),
        )


def _refresh_daily(ts: int):
    """Recompute daily_stats for the calendar day that contains unix timestamp ts."""
    with get_conn() as conn:
        date_str = conn.execute(
            "SELECT date(?, 'unixepoch')", (ts,)
        ).fetchone()[0]

        day_start = conn.execute(
            "SELECT strftime('%s', ?)", (date_str + " 00:00:00",)
        ).fetchone()[0]
        day_end = conn.execute(
            "SELECT strftime('%s', ?)", (date_str + " 23:59:59",)
        ).fetchone()[0]

        row = conn.execute("""
            SELECT
                SUM((MIN(end_time, ?) - MAX(start_time, ?)) / 60.0) AS minutes_below,
                COUNT(*)                                             AS flight_count,
                COUNT(DISTINCT icao24)                               AS unique_aircraft
            FROM flight_segments
            WHERE start_time <= ? AND end_time >= ?
        """, (day_end, day_start, day_end, day_start)).fetchone()

        conn.execute("""
            INSERT OR REPLACE INTO daily_stats
                (date, minutes_below, flight_count, unique_aircraft, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (
            date_str,
            row["minutes_below"] or 0,
            row["flight_count"]  or 0,
            row["unique_aircraft"] or 0,
        ))


# ── Read helpers ──────────────────────────────────────────────────────────────

def get_summary() -> dict:
    with get_conn() as conn:
        cy = conn.execute("""
            SELECT SUM(minutes_below) AS mins, SUM(flight_count) AS flights
            FROM daily_stats
            WHERE strftime('%Y', date) = strftime('%Y', 'now')
        """).fetchone()

        at = conn.execute("""
            SELECT SUM(minutes_below) AS mins, MIN(date) AS since
            FROM daily_stats
        """).fetchone()

        wd = conn.execute("""
            SELECT date, minutes_below FROM daily_stats
            ORDER BY minutes_below DESC LIMIT 1
        """).fetchone()

        lf = conn.execute("""
            SELECT fetched_at, qualifying_count
            FROM fetch_log ORDER BY id DESC LIMIT 1
        """).fetchone()

    return {
        "current_year_minutes": round(cy["mins"] or 0, 1),
        "current_year_flights": cy["flights"] or 0,
        "all_time_minutes":     round(at["mins"] or 0, 1),
        "data_since":           at["since"],
        "worst_day_date":       wd["date"]          if wd else None,
        "worst_day_minutes":    round(wd["minutes_below"], 1) if wd else 0,
        "last_updated":         lf["fetched_at"]    if lf else None,
    }


def get_yearly_stats() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT
                strftime('%Y', date)   AS year,
                SUM(minutes_below)     AS total_minutes,
                SUM(flight_count)      AS total_flights,
                COUNT(DISTINCT date)   AS days_with_data
            FROM daily_stats
            GROUP BY year
            ORDER BY year
        """).fetchall()
    return [dict(r) for r in rows]


def get_monthly_stats(year: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT
                strftime('%m', date)  AS month,
                SUM(minutes_below)    AS total_minutes,
                SUM(flight_count)     AS total_flights,
                COUNT(DISTINCT date)  AS days_with_data
            FROM daily_stats
            WHERE strftime('%Y', date) = ?
            GROUP BY month ORDER BY month
        """, (str(year),)).fetchall()
    return [dict(r) for r in rows]


def get_daily_stats(year: int, month: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT date, minutes_below, flight_count, unique_aircraft
            FROM daily_stats
            WHERE strftime('%Y', date) = ?
              AND strftime('%m', date) = ?
            ORDER BY date
        """, (str(year), f"{month:02d}")).fetchall()
    return [dict(r) for r in rows]


def get_available_years() -> list[int]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT DISTINCT CAST(strftime('%Y', date) AS INTEGER) AS year
            FROM daily_stats
            ORDER BY year
        """).fetchall()
    return [r["year"] for r in rows]
