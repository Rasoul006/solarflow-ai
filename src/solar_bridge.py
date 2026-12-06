"""Copy the forecast for the simulated hour into the factory solar meter.

The dashboard reads the controller's ``/meter`` endpoint. That meter is a
simulated value and starts at zero. This small bridge:

1. reads the controller's simulated clock,
2. gets the forecast for that date from ``solar.py``,
3. picks the value for the current simulated hour,
4. sends that value to the controller with ``POST /solar``.

Run it from the project root:

    ./venv/bin/python src/solar_bridge.py

If the controller is not on the default address, set ``FACTORY_URL``:

    FACTORY_URL=http://127.0.0.1:5001 ./venv/bin/python src/solar_bridge.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime

import requests
from dotenv import load_dotenv

from solar import get_solar_curve

DEFAULT_FACTORY_URL = "http://127.0.0.1:5000"


def get_json(url: str) -> dict:
    """GET a URL, stop on an HTTP error, and return the JSON body."""
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    return response.json()


def main() -> int:
    """Run the bridge once. Return 0 on success, 1 on a clear failure."""
    load_dotenv()
    base_url = os.getenv("FACTORY_URL", DEFAULT_FACTORY_URL).rstrip("/")

    try:
        clock_data = get_json(f"{base_url}/clock")
        config = get_json(f"{base_url}/config")
    except requests.exceptions.RequestException as error:
        print(f"ERROR: cannot reach the factory controller at {base_url}.")
        print(f"       {error}")
        print("       Start it with: flask --app src/controller run")
        return 1

    clock_text = clock_data.get("clock")
    if not clock_text:
        print("ERROR: the controller did not return a clock.")
        return 1

    try:
        now = datetime.fromisoformat(clock_text)
    except ValueError:
        print(f"ERROR: the controller clock is not a valid ISO time: {clock_text}")
        return 1

    date_str = now.strftime("%Y-%m-%d")
    hour_str = now.strftime("%Y-%m-%dT%H:00")

    solar_config = config.get("solar", {}) if isinstance(config, dict) else {}
    peak_kw = float(solar_config.get("peak_kw", 80.0))
    loss_factor = float(solar_config.get("loss_factor", 0.8))

    curve = get_solar_curve(date_str, peak_kw=peak_kw, loss_factor=loss_factor)
    match = next((item for item in curve if item["time"] == hour_str), None)
    if match is None:
        print(f"ERROR: the forecast has no entry for {hour_str}.")
        return 1

    try:
        response = requests.post(
            f"{base_url}/solar",
            json={"kw": match["solar_kw"]},
            timeout=10,
        )
        response.raise_for_status()
        meter = response.json()
    except requests.exceptions.RequestException as error:
        print(f"ERROR: could not set the solar meter: {error}")
        return 1

    print(f"Controller clock: {clock_text}")
    print(f"Forecast source:  {curve.source}")
    print(f"Forecast at {hour_str}: {match['solar_kw']} kW")
    print(
        "Meter now: "
        f"solar={meter.get('solar_kw')} kW, "
        f"load={meter.get('load_kw')} kW, "
        f"grid={meter.get('grid_kw')} kW"
    )

    if curve.source == "fallback":
        print("WARNING: no live or cached forecast was available, so the meter is 0.")
        print("         Check the internet or set the controller clock to a date with data.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
