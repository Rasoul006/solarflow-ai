"""Real solar forecast for SolarFlow AI.

This module asks Open-Meteo for the hourly shortwave radiation at the
demo factory, converts that radiation into PV power in kW, and keeps a
small cache so a demo can survive a short internet problem.

Open-Meteo is free for non-commercial use and needs no API key.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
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

# Open-Meteo forecasts at most 16 days ahead (today plus 15). One request
# fetches that whole range, so planning many dates costs one network call.
FORECAST_DAYS = 16
# Cached days older than this are dropped to keep the file small.
KEEP_PAST_DAYS = 7
# A forced refresh within this many seconds reuses the range just fetched,
# so one check of a plan with many dates still makes one request.
REFRESH_DEDUP_SECONDS = 60
_LAST_RANGE_FETCH = {"at": 0.0, "key": None}
# Each "no forecast" warning is printed once per date and reason.
_WARNED: set[tuple[str, str]] = set()


def _warn_once(date_str: str, reason: str, message: str) -> None:
    key = (date_str, reason.split("(")[0])
    if key not in _WARNED:
        _WARNED.add(key)
        print(message)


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
    """Read data/solar_curve.json as {"peak_kw", "loss_factor", "days": {...}}.

    Returns None if it is missing or broken. An older one-day cache file is
    read as a cache holding that one day.
    """
    try:
        with CACHE_PATH.open(encoding="utf-8") as handle:
            cache = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cache, dict):
        return None
    if "days" not in cache and cache.get("date"):
        cache = {
            "peak_kw": cache.get("peak_kw"),
            "loss_factor": cache.get("loss_factor"),
            "days": {
                cache["date"]: {"fetched_at": cache.get("fetched_at"), "hours": cache.get("hours")}
            },
        }
    if not isinstance(cache.get("days"), dict):
        return None
    return cache


def _cached_day(cache: dict | None, date_str: str, peak_kw: float, loss_factor: float) -> dict | None:
    """The cached entry for a date built with these settings, or None."""
    if not cache:
        return None
    if not _same_number(cache.get("peak_kw"), peak_kw):
        return None
    if not _same_number(cache.get("loss_factor"), loss_factor):
        return None
    day = cache["days"].get(date_str)
    if not isinstance(day, dict):
        return None
    hours = day.get("hours")
    if not isinstance(hours, list) or len(hours) != 24:
        return None
    return day


def _cache_is_usable(cache: dict | None, date_str: str, peak_kw: float, loss_factor: float) -> bool:
    """Check that a cached day matches this request and is less than 3 hours old."""
    day = _cached_day(cache, date_str, peak_kw, loss_factor)
    if day is None:
        return False
    try:
        fetched_at = datetime.fromisoformat(day["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return False
    age_hours = (datetime.now() - fetched_at).total_seconds() / 3600
    return age_hours < CACHE_MAX_AGE_HOURS


def _forecast_range(today: date | None = None) -> tuple[date, date]:
    """The first and last date Open-Meteo can forecast."""
    today = today or datetime.now().date()
    return today, today + timedelta(days=FORECAST_DAYS - 1)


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
    """Call Open-Meteo for one date and convert radiation into PV power (kW)."""
    return _fetch_range(date_str, date_str, peak_kw, loss_factor)[date_str]


def _fetch_range(start: str, end: str, peak_kw: float, loss_factor: float) -> dict[str, list]:
    """Call Open-Meteo once for every date from start to end (inclusive).

    Returns {date: 24 hour dictionaries}; radiation (W/m²) becomes PV kW.
    """
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        # Radiation drives the PV output; temperature and cloud cover are
        # returned too, so the manager can see why a day is weak.
        "hourly": "shortwave_radiation,temperature_2m,cloud_cover",
        "timezone": TIMEZONE,
        "start_date": start,
        "end_date": end,
    }
    response = requests.get(API_URL, params=params, timeout=10)
    response.raise_for_status()
    data = response.json()

    times = data["hourly"]["time"]
    radiation_values = data["hourly"]["shortwave_radiation"]
    radiation_by_time = dict(zip(times, radiation_values))
    temperature_by_time = dict(zip(times, data["hourly"].get("temperature_2m") or []))
    cloud_by_time = dict(zip(times, data["hourly"].get("cloud_cover") or []))

    days: dict[str, list] = {}
    day = date.fromisoformat(start)
    while day <= date.fromisoformat(end):
        date_str = day.isoformat()
        days[date_str] = _hours_for(
            date_str, radiation_by_time, temperature_by_time, cloud_by_time, peak_kw, loss_factor
        )
        day += timedelta(days=1)
    return days


def _hours_for(date_str: str, radiation_by_time: dict, temperature_by_time: dict,
               cloud_by_time: dict, peak_kw: float, loss_factor: float) -> list:
    """24 hourly PV entries for one date from the API's hourly values."""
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
    """Save one successful real forecast day."""
    _write_days({date_str: hours}, peak_kw, loss_factor)


def _write_days(days: dict[str, list], peak_kw: float, loss_factor: float) -> None:
    """Merge real forecast days into the cache and drop very old days."""
    cache = _read_cache()
    if not cache or not (
        _same_number(cache.get("peak_kw"), peak_kw) and _same_number(cache.get("loss_factor"), loss_factor)
    ):
        cache = {"days": {}}
    fetched_at = datetime.now().strftime("%Y-%m-%dT%H:%M")
    for date_str, hours in days.items():
        cache["days"][date_str] = {"fetched_at": fetched_at, "hours": hours}
    oldest = (datetime.now().date() - timedelta(days=KEEP_PAST_DAYS)).isoformat()
    kept = {d: v for d, v in sorted(cache["days"].items()) if d >= oldest}
    data = {
        "source": "open-meteo",
        "peak_kw": float(peak_kw),
        "loss_factor": float(loss_factor),
        "days": kept,
    }
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CACHE_PATH.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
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
        return _curve_from_hours(cache["days"][date_str]["hours"], "cache")

    first, last = _forecast_range()
    try:
        wanted = date.fromisoformat(date_str)
    except ValueError:
        return _zero_curve(date_str, "fallback")
    if wanted > last:
        # Open-Meteo cannot forecast this far ahead; asking would only fail.
        return _stale_or_zero(cache, date_str, peak_kw, loss_factor,
                              f"beyond the {FORECAST_DAYS}-day forecast range")

    try:
        if wanted >= first:
            key = (first.isoformat(), float(peak_kw), float(loss_factor))
            recent = (
                _LAST_RANGE_FETCH["key"] == key
                and time.monotonic() - _LAST_RANGE_FETCH["at"] < REFRESH_DEDUP_SECONDS
                and _cached_day(cache, date_str, peak_kw, loss_factor) is not None
            )
            if recent:
                return _curve_from_hours(cache["days"][date_str]["hours"], "open-meteo")
            days = _fetch_range(first.isoformat(), last.isoformat(), peak_kw, loss_factor)
            _LAST_RANGE_FETCH.update(at=time.monotonic(), key=key)
        else:
            days = _fetch_range(date_str, date_str, peak_kw, loss_factor)
    except (requests.exceptions.RequestException, ValueError, KeyError, TypeError, IndexError) as error:
        return _stale_or_zero(cache, date_str, peak_kw, loss_factor, f"Open-Meteo failed ({error})")

    _write_days(days, peak_kw, loss_factor)
    return _curve_from_hours(days[date_str], "open-meteo")


def _stale_or_zero(cache: dict | None, date_str: str, peak_kw: float, loss_factor: float,
                   reason: str) -> SolarCurve:
    """An older cached forecast for the date if there is one, else zero solar."""
    # A same-date cache is only safe if it was built with the same factory
    # settings; otherwise its kW values would be wrong.
    day = _cached_day(cache, date_str, peak_kw, loss_factor)
    if day is not None:
        print(f"WARNING: {reason}; using cached forecast for {date_str}.")
        return _curve_from_hours(day["hours"], "cache")
    _warn_once(date_str, reason,
               f"WARNING: {reason}; no usable cache for {date_str}. Returning zero solar output.")
    return _zero_curve(date_str, "fallback")
