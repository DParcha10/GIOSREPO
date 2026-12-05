"""USGS Water Data APIs (OGC API - Features, v1).

Replaces the legacy waterservices.usgs.gov NWIS endpoints, which USGS
decommissions on 22 February 2027. Docs: https://api.waterdata.usgs.gov/

Requests work without a key at a low hourly rate. Set USGS_API_KEY (a free
api.data.gov key) for higher limits; it is sent as the X-Api-Key header.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

BASE = "https://api.waterdata.usgs.gov/ogcapi/v1"
DISCHARGE = "00060"      # stream discharge, ft^3/s
GAGE_HEIGHT = "00065"    # gage height, ft
WATER_TEMP = "00010"     # water temperature, deg C
DAILY_MEAN = "00003"     # statistic code for the daily mean


def location_id(site_id: str) -> str:
    """'08114000' -> 'USGS-08114000'; already-prefixed ids pass through."""
    return site_id if "-" in site_id else f"USGS-{site_id}"


def headers() -> dict:
    key = os.getenv("USGS_API_KEY")
    return {"X-Api-Key": key} if key else {}


def daily_params(site_id: str, days: int) -> dict:
    return {
        "f": "json",
        "monitoring_location_id": location_id(site_id),
        "parameter_code": DISCHARGE,
        "statistic_id": DAILY_MEAN,
        "time": f"P{days}D",
        "limit": 10000,
        "skipGeometry": "true",
        "properties": "time_series_id,time,value,approval_status",
    }


def parse_daily(features: list) -> list[dict]:
    """Feature list -> [{date, discharge_cfs, provisional}] sorted by date.

    A gauge can carry more than one discharge series; the longest is kept.
    Missing or non-numeric values (ice, equipment failure) are dropped.
    """
    by_series: dict[str, dict[str, dict]] = {}
    for f in features:
        p = f.get("properties") or {}
        try:
            q = float(p.get("value"))
        except (TypeError, ValueError):
            continue
        if q < 0 or not p.get("time"):
            continue
        day = str(p["time"])[:10]
        by_series.setdefault(p.get("time_series_id") or "", {})[day] = {
            "date": day,
            "discharge_cfs": q,
            "provisional": p.get("approval_status") != "Approved",
        }
    if not by_series:
        return []
    best = max(by_series.values(), key=len)
    return [best[d] for d in sorted(best)]


def latest_params(site_id: str) -> dict:
    return {
        "f": "json",
        "monitoring_location_id": location_id(site_id),
        "skipGeometry": "true",
        "properties": "parameter_code,time,value",
    }


def parse_latest(features: list, max_age_hours: float = 72, now: datetime | None = None) -> dict:
    """Latest instantaneous readings -> {parameter_code: float}.

    The latest-continuous collection keeps the last value of every series a
    gauge ever reported, including sensors retired years ago, so readings
    older than max_age_hours are dropped rather than shown as current.
    """
    now = now or datetime.now(timezone.utc)
    out: dict[str, float] = {}
    for f in features:
        p = f.get("properties") or {}
        code = p.get("parameter_code")
        try:
            val = float(p.get("value"))
            t = datetime.fromisoformat(str(p.get("time")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        if (now - t).total_seconds() > max_age_hours * 3600:
            continue
        if code and code not in out:
            out[code] = val
    return out
