"""
FastAPI application for POUkeepQuietSkies.org

Serves:
  /api/*          — JSON data endpoints
  /               — static frontend (index.html)
  /css, /js       — static assets
"""

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from backend import database, fetcher, config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(name)s  %(levelname)s  %(message)s",
)
log = logging.getLogger("app")

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"


# ── Startup / shutdown ────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    fetcher.start_polling()
    log.info("%s backend started", config.SITE_NAME)
    yield
    fetcher.stop_polling()
    log.info("Backend stopped.")


app = FastAPI(
    title=config.SITE_NAME,
    description="Aircraft noise monitor for KPOU – Hudson Valley Regional Airport",
    lifespan=lifespan,
)


# ── API routes ────────────────────────────────────────────────────────────────

@app.get("/api/summary")
def api_summary():
    """Headline numbers for the dashboard cards."""
    return database.get_summary()


@app.get("/api/years")
def api_years():
    """List of years that have data."""
    return database.get_available_years()


@app.get("/api/stats/yearly")
def api_yearly():
    """Year-by-year totals — used for the main trend chart."""
    rows = database.get_yearly_stats()
    return [
        {
            "year":         int(r["year"]),
            "total_minutes": round(r["total_minutes"] or 0, 1),
            "total_flights": r["total_flights"] or 0,
            "days_with_data": r["days_with_data"] or 0,
        }
        for r in rows
    ]


@app.get("/api/stats/monthly/{year}")
def api_monthly(year: int):
    """Monthly breakdown for a given year."""
    if year < 2000 or year > 2100:
        raise HTTPException(400, "Invalid year")
    rows = database.get_monthly_stats(year)
    month_names = [
        "Jan","Feb","Mar","Apr","May","Jun",
        "Jul","Aug","Sep","Oct","Nov","Dec",
    ]
    return [
        {
            "month":         int(r["month"]),
            "month_name":    month_names[int(r["month"]) - 1],
            "total_minutes": round(r["total_minutes"] or 0, 1),
            "total_flights": r["total_flights"] or 0,
        }
        for r in rows
    ]


@app.get("/api/stats/daily/{year}/{month}")
def api_daily(year: int, month: int):
    """Daily breakdown for a given year/month."""
    if year < 2000 or year > 2100:
        raise HTTPException(400, "Invalid year")
    if month < 1 or month > 12:
        raise HTTPException(400, "Invalid month")
    rows = database.get_daily_stats(year, month)
    return [
        {
            "date":          r["date"],
            "minutes_below": round(r["minutes_below"] or 0, 1),
            "flight_count":  r["flight_count"] or 0,
            "unique_aircraft": r["unique_aircraft"] or 0,
        }
        for r in rows
    ]


@app.get("/api/health")
def api_health():
    return {"status": "ok", "site": config.SITE_NAME}


# ── Static frontend ───────────────────────────────────────────────────────────

app.mount("/css", StaticFiles(directory=str(FRONTEND_DIR / "css")), name="css")
app.mount("/js",  StaticFiles(directory=str(FRONTEND_DIR / "js")),  name="js")


@app.get("/")
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))
