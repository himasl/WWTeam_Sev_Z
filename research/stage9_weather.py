"""Download and normalize daily ERA5-Seamless context; publication dates are unknown."""
import argparse
from datetime import date, timedelta
import json
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

STATIONS = {"yana-ust-kuyga": (69.995918, 135.560194), "yana-nizhneyansk": (71.442054, 136.163677)}
PERIOD = ("2024-01-01", "2026-12-05")
FIELDS = {"temperature_2m_mean": "°C", "precipitation_sum": "mm",
          "snowfall_sum": "cm", "wind_speed_10m_max": "km/h"}
SOURCE = "https://archive-api.open-meteo.com/v1/archive?" + urlencode({
    "latitude": ",".join(str(lat) for lat, _ in STATIONS.values()),
    "longitude": ",".join(str(lon) for _, lon in STATIONS.values()),
    "start_date": PERIOD[0], "end_date": PERIOD[1], "daily": ",".join(FIELDS),
    "models": "era5_seamless", "timezone": "GMT"})


def normalize(raw):
    if not isinstance(raw, list) or len(raw) != len(STATIONS):
        raise ValueError("unexpected number of weather grid cells")
    start, end = map(date.fromisoformat, PERIOD)
    days = [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]
    cells = {}
    for (station, (lat, lon)), response in zip(STATIONS.items(), raw, strict=True):
        actual = (response["latitude"], response["longitude"])
        if abs(actual[0] - lat) > .26 or abs(actual[1] - lon) > .26 or response["utc_offset_seconds"] != 0:
            raise ValueError("unexpected weather cell coordinates or timezone")
        daily, units = response["daily"], response["daily_units"]
        if daily["time"] != days or any(units[key] != unit or len(daily[key]) != len(days)
                                         for key, unit in FIELDS.items()):
            raise ValueError("unexpected weather dates, units or column length")
        for key in FIELDS:
            if any(value is not None and (type(value) not in {float, int} or not isfinite(value)
                                         or key != "temperature_2m_mean" and value < 0) for value in daily[key]):
                raise ValueError(f"invalid weather observation: {key}")
        cells[station] = {"requested_coordinates": [lat, lon], "grid_coordinates": actual,
                          "columns": {key: daily[key] for key in FIELDS},
                          "covered_days": {key: sum(value is not None for value in daily[key]) for key in FIELDS}}
    return {"schema": "zavoz.stage9.weather-context.v1", "source_url": SOURCE,
            "attribution": "Open-Meteo, ERA5-Seamless / Copernicus Climate Change Service",
            "provenance": "MODELLED_REANALYSIS", "published_date": None,
            "forecast_feature_eligible": False, "timezone": "UTC", "observation_dates": days,
            "units": FIELDS, "stations": cells}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="cached Open-Meteo JSON")
    parser.add_argument("--output", type=Path, default=Path("data/yana/stage9/weather_reanalysis.json"))
    args = parser.parse_args()
    if args.input:
        raw = json.loads(args.input.read_bytes())
    else:
        with urlopen(SOURCE, timeout=40) as response:
            raw = json.load(response)
    data = normalize(raw)
    args.output.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n",
                           encoding="utf-8")


if __name__ == "__main__":
    main()
