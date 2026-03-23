"""
Live poller for OpenSky Network state vectors near KPOU.

Runs in a background thread; detects qualifying aircraft (below 5,000 ft,
within 5 statute miles, not on ground) and writes closed flight_segments
to SQLite once an aircraft leaves the zone or goes silent.
"""

import math
import time
import logging
import threading
from typing import Optional

import requests

from backend import config
from backend import database

log = logging.getLogger("fetcher")

OPENSKY_URL = "https://opensky-network.org/api/states/all"

# ── OAuth2 token cache ────────────────────────────────────────────────────────

_token: Optional[str] = None
_token_expiry: float  = 0.0


def _get_token() -> Optional[str]:
    """Return a valid OAuth2 bearer token, refreshing if needed."""
    global _token, _token_expiry

    if not config.OPENSKY_CLIENT_ID or not config.OPENSKY_CLIENT_SECRET:
        return None   # anonymous access

    if _token and time.time() < _token_expiry - 30:
        return _token   # still valid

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
        payload      = resp.json()
        _token       = payload["access_token"]
        _token_expiry = time.time() + payload.get("expires_in", 1800)
        log.info("OAuth2 token refreshed (expires in %ds)", payload.get("expires_in", 1800))
        return _token
    except Exception as exc:
        log.warning("OAuth2 token fetch failed: %s", exc)
        return None

# ── Geometry helpers ──────────────────────────────────────────────────────────

def haversine_sm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in statute miles."""
    R = 3958.8  # Earth radius in statute miles
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi    = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2)
    return 2 * R * math.asin(math.sqrt(a))


def qualifies(state: list) -> bool:
    """
    Return True if this OpenSky state vector meets all criteria:
      - valid lat/lon
      - within RADIUS_SM of KPOU
      - baro_altitude < ALTITUDE_THRESHOLD_M
      - not on ground
    """
    # state vector indices per OpenSky docs:
    # [icao24, callsign, origin, time_pos, last_contact,
    #  lon, lat, baro_alt, on_ground, velocity,
    #  true_track, vert_rate, sensors, geo_alt, squawk, spi, pos_src]
    lon       = state[5]
    lat       = state[6]
    baro_alt  = state[7]   # metres; None if unknown
    on_ground = state[8]

    if lat is None or lon is None or baro_alt is None:
        return False
    if on_ground:
        return False
    if baro_alt >= config.ALTITUDE_THRESHOLD_M:
        return False
    dist = haversine_sm(config.KPOU_LAT, config.KPOU_LON, lat, lon)
    return dist <= config.RADIUS_SM


# ── OpenSky fetch ─────────────────────────────────────────────────────────────

def fetch_states() -> Optional[list]:
    """
    Call OpenSky REST API and return raw state vectors (list of lists).
    Returns None on error.
    """
    params = {
        "lamin": config.BBOX_LAMIN,
        "lamax": config.BBOX_LAMAX,
        "lomin": config.BBOX_LOMIN,
        "lomax": config.BBOX_LOMAX,
    }
    headers = {}
    token = _get_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        resp = requests.get(OPENSKY_URL, params=params, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("states") or []
    except Exception as exc:
        log.warning("OpenSky fetch error: %s", exc)
        return None


# ── Segment tracker ───────────────────────────────────────────────────────────

class SegmentTracker:
    """
    Maintains in-memory state of 'active' aircraft currently qualifying.
    On each poll tick, open/continue/close segments as aircraft appear/disappear.
    """

    def __init__(self):
        # icao24 → {start_time, last_seen, callsign, min_alt_m, max_alt_m}
        self._active: dict[str, dict] = {}

    def update(self, now_ts: int, qualifying: list[list]):
        """Process one batch of qualifying state vectors."""
        current_icao = set()

        for state in qualifying:
            icao24   = state[0]
            callsign = (state[1] or "").strip() or None
            baro_alt = state[7]
            current_icao.add(icao24)

            if icao24 in self._active:
                seg = self._active[icao24]
                seg["last_seen"] = now_ts
                seg["min_alt_m"] = min(seg["min_alt_m"], baro_alt)
                seg["max_alt_m"] = max(seg["max_alt_m"], baro_alt)
                if callsign:
                    seg["callsign"] = callsign
            else:
                self._active[icao24] = {
                    "start_time": now_ts,
                    "last_seen":  now_ts,
                    "callsign":   callsign,
                    "min_alt_m":  baro_alt,
                    "max_alt_m":  baro_alt,
                }

        # Close segments for aircraft no longer qualifying
        gone = [k for k in self._active if k not in current_icao]
        for icao24 in gone:
            seg = self._active.pop(icao24)
            gap = now_ts - seg["last_seen"]
            if gap > config.SEGMENT_GAP_SECONDS:
                # Aircraft went silent; end segment at last confirmed sighting
                self._close(icao24, seg, seg["last_seen"])
            # else: aircraft might reappear within the gap window; wait a tick

    def close_all(self, now_ts: int):
        """Close all open segments (called on shutdown)."""
        for icao24, seg in list(self._active.items()):
            self._close(icao24, seg, now_ts)
        self._active.clear()

    def expire_stale(self, now_ts: int):
        """Force-close segments that haven't been seen for > SEGMENT_GAP_SECONDS."""
        stale = [
            k for k, seg in self._active.items()
            if now_ts - seg["last_seen"] > config.SEGMENT_GAP_SECONDS
        ]
        for icao24 in stale:
            seg = self._active.pop(icao24)
            self._close(icao24, seg, seg["last_seen"])

    @staticmethod
    def _close(icao24: str, seg: dict, end_time: int):
        duration = end_time - seg["start_time"]
        if duration < 10:
            return  # ignore noise (< 10 second blip)
        log.debug(
            "Closing segment %s %s → %s  (%.1f min)",
            icao24, seg["start_time"], end_time, duration / 60,
        )
        database.insert_segment(
            icao24    = icao24,
            callsign  = seg["callsign"],
            start_time= seg["start_time"],
            end_time  = end_time,
            min_alt_m = seg["min_alt_m"],
            max_alt_m = seg["max_alt_m"],
            source    = "live",
        )


# ── Background polling loop ───────────────────────────────────────────────────

_stop_event  = threading.Event()
_poll_thread: Optional[threading.Thread] = None


def start_polling():
    """Start the background polling thread (idempotent)."""
    global _poll_thread
    if _poll_thread and _poll_thread.is_alive():
        return
    _stop_event.clear()
    _poll_thread = threading.Thread(target=_poll_loop, daemon=True, name="kpou-poller")
    _poll_thread.start()
    log.info("Live polling started (interval=%ds)", config.POLL_INTERVAL_SECONDS)


def stop_polling():
    """Signal the polling thread to stop."""
    _stop_event.set()


def _poll_loop():
    tracker = SegmentTracker()
    while not _stop_event.is_set():
        now = int(time.time())
        states = fetch_states()

        if states is None:
            database.log_fetch(0, 0, error="fetch_failed")
        else:
            qualifying = [s for s in states if qualifies(s)]
            tracker.update(now, qualifying)
            tracker.expire_stale(now)
            database.log_fetch(len(states), len(qualifying))
            log.info("Poll OK — %d total, %d qualifying", len(states), len(qualifying))

        _stop_event.wait(config.POLL_INTERVAL_SECONDS)

    tracker.close_all(int(time.time()))
    log.info("Polling stopped.")
