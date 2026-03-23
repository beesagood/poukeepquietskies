import os

# ── Airport ──────────────────────────────────────────────────────────────────
KPOU_LAT  = 41.6265
KPOU_LON  = -73.8846
KPOU_ICAO = "KPOU"
KPOU_NAME = "Hudson Valley Regional Airport, Poughkeepsie NY"

# ── Monitoring parameters ─────────────────────────────────────────────────────
RADIUS_SM              = 5.0          # statute miles
ALTITUDE_THRESHOLD_FT  = 5000
ALTITUDE_THRESHOLD_M   = ALTITUDE_THRESHOLD_FT * 0.3048   # 1524.0 m

# Bounding box (slightly larger than 5 sm; haversine check filters precisely)
# 1 deg lat ≈ 69 sm  |  1 deg lon at 41.6° ≈ 52 sm
_LAT_DELTA = RADIUS_SM / 69.0   # ~0.0725°
_LON_DELTA = RADIUS_SM / 52.0   # ~0.0962°
BBOX_LAMIN = KPOU_LAT - _LAT_DELTA   # 41.5540
BBOX_LAMAX = KPOU_LAT + _LAT_DELTA   # 41.6990
BBOX_LOMIN = KPOU_LON - _LON_DELTA   # -73.9808
BBOX_LOMAX = KPOU_LON + _LON_DELTA   # -73.7884

# ── Live-fetch settings ───────────────────────────────────────────────────────
POLL_INTERVAL_SECONDS = 60     # how often to query OpenSky
SEGMENT_GAP_SECONDS   = 120    # gap > 2 min → treat as new flight segment

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH  = os.path.join(BASE_DIR, "data", "kpou.db")

# ── OpenSky OAuth2 credentials ───────────────────────────────────────────────
# Basic auth deprecated March 18 2026. Create an API client at:
# opensky-network.org → Account → API Clients → New Client
OPENSKY_CLIENT_ID     = os.getenv("OPENSKY_CLIENT_ID", "")
OPENSKY_CLIENT_SECRET = os.getenv("OPENSKY_CLIENT_SECRET", "")
OPENSKY_TOKEN_URL     = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"

# ── Site ──────────────────────────────────────────────────────────────────────
SITE_NAME = "POUkeepQuietSkies.org"
