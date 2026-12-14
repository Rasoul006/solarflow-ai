"""Tests for the real solar forecast module.

Run from the project root:

    ./venv/bin/python src/test_solar.py

The first call is forced to use the real Open-Meteo API. The second call
must come from the cache. A final small test forces a network failure to
check the safe fallback.
"""

from datetime import datetime
from pathlib import Path
import tempfile
from unittest.mock import patch

import requests

from solar import get_solar_curve


def check(label: str, condition: bool, detail="") -> None:
    """Print PASS for a true check, or stop with a clear error."""
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def fetch_today_or_fallback():
    """Try today's date first, then the date from the task if the API rejects it."""
    today = datetime.now().strftime("%Y-%m-%d")
    last_curve = None
    for date_str in (today, "2026-12-06"):
        last_curve = get_solar_curve(date_str, force_refresh=True)
        if last_curve.source == "open-meteo":
            return date_str, last_curve
    return today, last_curve


def main() -> None:
    date_str, curve = fetch_today_or_fallback()

    check("first call used the real Open-Meteo API", curve.source == "open-meteo", curve.source)
    check("exactly 24 hourly entries", len(curve) == 24, len(curve))
    check(
        "all values are between 0 and 64",
        all(0 <= item["solar_kw"] <= 64 for item in curve),
        curve,
    )
    check(
        "midnight is zero",
        curve[0]["time"].endswith("T00:00") and curve[0]["solar_kw"] == 0,
        curve[0],
    )
    check("some daylight output", max(item["solar_kw"] for item in curve) > 0, curve)

    second = get_solar_curve(date_str)
    check("second call came from cache", second.source == "cache", second.source)
    check("cached values match the first call", second == curve, "cache differs")

    # One request fills the whole forecast range, so other dates come from the cache.
    from datetime import timedelta
    if date_str == datetime.now().strftime("%Y-%m-%d"):
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        check("one request cached the next days too", get_solar_curve(tomorrow).source == "cache")

    # Beyond the 16-day forecast range no request is made.
    far = (datetime.now() + timedelta(days=40)).strftime("%Y-%m-%d")
    with patch("solar.requests.get", side_effect=AssertionError("no request expected")):
        beyond = get_solar_curve(far, force_refresh=True)
    check("a date beyond the forecast range makes no request", beyond.source == "fallback", beyond.source)

    print()
    print(f"{'time':<22}{'solar_kw'}")
    for item in curve:
        print(f"{item['time']:<22}{item['solar_kw']}")

    # Fallback test: an empty temporary cache plus a forced network error.
    with tempfile.TemporaryDirectory() as temp_dir:
        empty_cache = Path(temp_dir) / "solar_curve.json"
        with patch("solar.CACHE_PATH", empty_cache):
            with patch(
                "solar.requests.get",
                side_effect=requests.exceptions.ConnectionError("test"),
            ):
                fallback = get_solar_curve("2030-01-01", force_refresh=True)

    check(
        "network failure returns 24 zeros",
        len(fallback) == 24 and all(item["solar_kw"] == 0 for item in fallback),
        fallback,
    )
    check("fallback source is fallback", fallback.source == "fallback", fallback.source)

    print("\nPASS")


if __name__ == "__main__":
    main()
