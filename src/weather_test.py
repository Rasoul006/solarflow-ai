import requests

# Example location: Irbid, Jordan. Change it to your fake factory's location.
url = "https://api.open-meteo.com/v1/forecast"
params = {
    "latitude": 32.55,
    "longitude": 35.85,
    "hourly": "shortwave_radiation,cloud_cover,temperature_2m",
    "forecast_days": 2,
    "timezone": "Asia/Amman",
}

response = requests.get(url, params=params, timeout=10)
response.raise_for_status()      # stops with an error if the request failed
data = response.json()

times = data["hourly"]["time"]
sun = data["hourly"]["shortwave_radiation"]   # sunshine strength in W/m2

# Print the first 24 hours
for t, s in list(zip(times, sun))[:24]:
    print(t, "->", s, "W/m2")