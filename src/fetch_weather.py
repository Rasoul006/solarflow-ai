"""Download about 30 days of hourly weather for the demo factory.

Proposal section 5 lists "weather and solar radiation: hourly for thirty
days at one site (about 720 records)". This script fetches exactly that from
Open-Meteo: the last 14 days plus the next 16 days (the longest free
forecast), hourly shortwave radiation, temperature, and cloud cover for
Irbid, and writes it to ``data/weather_30d.csv`` with the PV output that
``solar.py`` would compute from the same radiation.

The planner itself still asks Open-Meteo per date (``solar.py``); this file
is the documented data set for the report, the comparison, and the judges.

Weather data by Open-Meteo.com (CC BY 4.0), based on national weather
services. Run from the project root::

    python src/fetch_weather.py
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import requests

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import solar

PROJECT_ROOT = SRC_DIR.parent
OUTPUT = PROJECT_ROOT / "data" / "weather_30d.csv"
PAST_DAYS = 14
FORECAST_DAYS = 16
ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"


def fetch(peak_kw: float, loss_factor: float, http=requests) -> list[dict]:
    """Return one row per hour for the past 14 and next 16 days."""
    params = {
        "latitude": solar.LATITUDE,
        "longitude": solar.LONGITUDE,
        "hourly": "shortwave_radiation,temperature_2m,cloud_cover",
        "timezone": solar.TIMEZONE,
        "past_days": PAST_DAYS,
        "forecast_days": FORECAST_DAYS,
    }
    response = http.get(solar.API_URL, params=params, timeout=30)
    response.raise_for_status()
    hourly = response.json()["hourly"]
    rows = []
    for index, time_str in enumerate(hourly["time"]):
        radiation = max(0.0, float(hourly["shortwave_radiation"][index] or 0.0))
        solar_kw = min((radiation / 1000.0) * peak_kw * loss_factor, peak_kw * loss_factor)
        rows.append({
            "time": time_str,
            "shortwave_radiation_w_m2": radiation,
            "temperature_c": hourly["temperature_2m"][index],
            "cloud_cover_pct": hourly["cloud_cover"][index],
            "pv_output_kw": round(solar_kw, 2),
        })
    return rows


def write_csv(rows: list[dict], path: Path = OUTPUT) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        handle.write(f"# {ATTRIBUTION}. Site: Irbid ({solar.LATITUDE}, {solar.LONGITUDE}), "
                     f"timezone {solar.TIMEZONE}. Fetched {datetime.now():%Y-%m-%dT%H:%M}. "
                     "Past values are model reanalysis/observations; future values are forecasts.\n")
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def main() -> int:
    factory = json.loads((PROJECT_ROOT / "data" / "factory.json").read_text(encoding="utf-8"))
    try:
        rows = fetch(float(factory["solar"]["peak_kw"]), float(factory["solar"]["loss_factor"]))
    except (requests.exceptions.RequestException, KeyError, ValueError) as error:
        print(f"Could not fetch the weather from Open-Meteo: {error}")
        return 1
    path = write_csv(rows)
    print(f"Wrote {len(rows)} hourly records to {path}")
    print(ATTRIBUTION)
    return 0


if __name__ == "__main__":
    sys.exit(main())
