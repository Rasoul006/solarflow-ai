"""Real solar forecast for SolarFlow AI.

This module asks Open-Meteo for the hourly shortwave radiation at the
demo factory, converts that radiation into PV power in kW, and keeps a
small cache so a demo can survive a short internet problem.

Open-Meteo is free for non-commercial use and needs no API key.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import requests

# The project root is one folder above this file (src/ -> project root).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = PROJECT_ROOT / "data" / "solar_curve.json"

# Demo factory location: Irbid, Jordan.
LATITUDE = 32.55
LONGITUDE = 35.85
TIMEZONE = "Asia/Amman"
API_URL = "https://api.open-meteo.com/v1/forecast"

# A cache younger than this can be reused without asking Open-Meteo again.
CACHE_MAX_AGE_HOURS = 3


class SolarCurve(list):
    """A list of 24 hour dictionaries that also records its source.

    It behaves exactly like a normal list, so the rest of the project can
    loop over it. The extra ``source`` attribute is useful for tests and
    for telling the manager whether the numbers are live or cached.
    """

    source = "unknown"


def _same_number(first, second) -> bool:
    """Return True when two values are numbers and are equal."""
    try:
        return float(first) == float(second)
    except (TypeError, ValueError):
        return False


def _read_cache() -> dict | None:
    """Read data/solar_curve.json. Return None if it is missing or broken."""
    try:
        with CACHE_PATH.open(encoding="utf-8") as handle:
            cache = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    return cache if isinstance(cache, dict) else None


def _cache_is_usable(cache: dict | None, date_str: str, peak_kw: float, loss_factor: float) -> bool:
    """Check that a cache matches this request and is less than 3 hours old."""
    if not cache:
        return False
    if cache.get("date") != date_str:
        return False
    if not _same_number(cache.get("peak_kw"), peak_kw):
        return False
    if not _same_number(cache.get("loss_factor"), loss_factor):
        return False
    hours = cache.get("hours")
    if not isinstance(hours, list) or len(hours) != 24:
        return False
    try:
        fetched_at = datetime.fromisoformat(cache["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return False
    age_hours = (datetime.now() - fetched_at).total_seconds() / 3600
    return age_hours < CACHE_MAX_AGE_HOURS


def _curve_from_hours(hours: list, source: str) -> SolarCurve:
    """Wrap a list of hour dictionaries in a SolarCurve with a source label."""
    curve = SolarCurve(hours)
    curve.source = source
    return curve


def _zero_curve(date_str: str, source: str) -> SolarCurve:
    """Build 24 hours of zero solar output."""
    hours = [
        {"time": f"{date_str}T{hour:02d}:00", "solar_kw": 0.0}
        for hour in range(24)
    ]
    return _curve_from_hours(hours, source)


def _fetch_from_open_meteo(date_str: str, peak_kw: float, loss_factor: float) -> list:
    """Call Open-Meteo and convert radiation (W/m²) into PV power (kW)."""
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        # Radiation drives the PV output; temperature and cloud cover are
        # returned too, so the manager can see why a day is weak.
        "hourly": "shortwave_radiation,temperature_2m,cloud_cover",
        "timezone": TIMEZONE,
        "start_date": date_str,
        "end_date": date_str,
    }
    response = requests.get(API_URL, params=params, timeout=10)
    response.raise_for_status()
    data = response.json()

    times = data["hourly"]["time"]
    radiation_values = data["hourly"]["shortwave_radiation"]
    radiation_by_time = dict(zip(times, radiation_values))
    temperature_by_time = dict(zip(times, data["hourly"].get("temperature_2m") or []))
    cloud_by_time = dict(zip(times, data["hourly"].get("cloud_cover") or []))

    hours = []
    for hour in range(24):
        time_str = f"{date_str}T{hour:02d}:00"
        radiation = radiation_by_time.get(time_str)
        if radiation is None:
            radiation = 0.0
        radiation = max(0.0, float(radiation))

        # kW is power. kWh is energy. Because each step is one hour,
        # the kW value is also the kWh for that hour.
        solar_kw = (radiation / 1000.0) * peak_kw * loss_factor
        solar_kw = min(solar_kw, peak_kw * loss_factor)
        entry = {"time": time_str, "solar_kw": round(solar_kw, 2)}
        if temperature_by_time.get(time_str) is not None:
            entry["temperature_c"] = float(temperature_by_time[time_str])
        if cloud_by_time.get(time_str) is not None:
            entry["cloud_cover_pct"] = float(cloud_by_time[time_str])
        hours.append(entry)

    return hours


def _write_cache(date_str: str, peak_kw: float, loss_factor: float, hours: list) -> None:
    """Save a successful real forecast so a later call can reuse it."""
    cache = {
        "date": date_str,
        "source": "open-meteo",
        "fetched_at": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "peak_kw": float(peak_kw),
        "loss_factor": float(loss_factor),
        "hours": hours,
    }
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CACHE_PATH.open("w", encoding="utf-8") as handle:
        json.dump(cache, handle, indent=2)
        handle.write("\n")


def get_solar_curve(
    date_str: str,
    peak_kw: float = 80.0,
    loss_factor: float = 0.8,
    force_refresh: bool = False,
) -> SolarCurve:
    """Return 24 hourly PV output values for one date.

    Args:
        date_str: Date in YYYY-MM-DD format.
        peak_kw: Installed PV capacity in kW.
        loss_factor: Share of peak capacity that reaches the factory.
        force_refresh: Ignore a fresh cache and ask Open-Meteo again.

    Returns:
        A SolarCurve (a list) of 24 dictionaries:
        [{"time": "2026-12-06T00:00", "solar_kw": 0.0}, ...]
    """
    cache = _read_cache()

    if not force_refresh and _cache_is_usable(cache, date_str, peak_kw, loss_factor):
        return _curve_from_hours(cache["hours"], "cache")

    try:
        hours = _fetch_from_open_meteo(date_str, peak_kw, loss_factor)
    except (requests.exceptions.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
        # A same-date cache is only safe if it was built with the same
        # factory settings; otherwise its kW values would be wrong.
        same_date = cache and cache.get("date") == date_str
        same_settings = same_date and _same_number(cache.get("peak_kw"), peak_kw) and _same_number(
            cache.get("loss_factor"), loss_factor
        )
        if same_settings:
            hours = cache.get("hours")
            if isinstance(hours, list) and len(hours) == 24:
                print(f"WARNING: Open-Meteo failed ({error}); using cached forecast for {date_str}.")
                return _curve_from_hours(hours, "cache")

        print(f"WARNING: Open-Meteo failed ({error}); no usable cache for {date_str}. Returning zero solar output.")
        return _zero_curve(date_str, "fallback")

    _write_cache(date_str, peak_kw, loss_factor, hours)
    return _curve_from_hours(hours, "open-meteo")


if __name__ == "__main__":
    import sys

    requested_date = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
    curve = get_solar_curve(requested_date)
    print(f"source: {curve.source}")
    print(f"{'time':<22}{'solar_kw'}")
    for item in curve:
        print(f"{item['time']:<22}{item['solar_kw']}")
