"""Optional download of public, explicitly selected hydrological sources into a private cache."""

import argparse
import csv
from collections import defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import Request, urlopen

from zavoz.domain import InvalidInput
from zavoz.forecast import DAY, Level
from zavoz.forecast_stage5 import GaugeSeries, fingerprint

ENDPOINT = "https://level-satellite.ru/api/export"
GMVO_POSTS = {"3446": "Усть-Куйга", "3864": "Нижнеянск"}
GMVO_FIELDS = ["Дата", "Уровень (см)", "Источник уровня", "Нуль поста (м)", "Система высот"]
DATE_FROM, DATE_TO = "2008-01-01", "2023-12-31"


def fetch_gmvo(destination):
    destination.mkdir(parents=True, exist_ok=True)
    for code in GMVO_POSTS:
        payload = {"post_code": code, "date_from": DATE_FROM, "date_to": DATE_TO, "fmt": "csv"}
        request = Request(ENDPOINT, json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json", "Accept": "text/csv"})
        with urlopen(request, timeout=30) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000 or data.decode("utf-8-sig").splitlines()[0].split(",") != GMVO_FIELDS:
            raise InvalidInput(f"unexpected level export for post {code}")
        (destination / f"level-{code}.csv").write_bytes(data)


def gmvo_series(root, lag, *, seasonal=True):
    series, sources = {}, {}
    for code, station in GMVO_POSTS.items():
        path = root / f"level-{code}.csv"
        raw_rows = []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != GMVO_FIELDS:
                raise InvalidInput(f"unexpected columns in {path.name}")
            for row in reader:
                day = date.fromisoformat(row["Дата"])
                if row["Источник уровня"] != "gmvo":
                    raise InvalidInput("mixed level data products")
                if not date.fromisoformat(DATE_FROM) <= day <= date.fromisoformat(DATE_TO):
                    raise InvalidInput("observation date outside requested export")
                raw_rows.append((day, float(row["Уровень (см)"]), row["Нуль поста (м)"], row["Система высот"]))
        datums = {(datum, basis) for _, _, datum, basis in raw_rows}
        if len(datums) != 1 or len({day for day, *_ in raw_rows}) != len(raw_rows):
            raise InvalidInput("duplicate or changed datum in archival export")
        rows = [Level(station, day, day + lag * DAY, value, "cm", f"{ENDPOINT}#post-{code}")
                for day, value, *_ in raw_rows if not seasonal or 6 <= day.month <= 9]
        series[station] = GaugeSeries(rows, feature_lag=lag)
        dates = [day for day, *_ in raw_rows]
        sources[station] = {
            "publisher": "АИС ГМВО via Уровень-Спутник", "post_code": code, "url": ENDPOINT,
            "sha256": sha256(path.read_bytes()).hexdigest(), "raw_rows": len(raw_rows),
            "first_observation": min(dates).isoformat(), "last_observation": max(dates).isoformat(),
            "modeled_rows": len(rows), "datum_metadata": list(datums)[0],
            "actual_available_at": None, "assumed_lag_days": lag, "series_id": fingerprint([code, "gmvo"]),
            "scope": "archival research, unverified equivalence to bulletin datum",
        }
    return series, sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gmvo-dir", type=Path, required=True)
    args = parser.parse_args()
    fetch_gmvo(args.gmvo_dir)
    print(json.dumps(gmvo_series(args.gmvo_dir, 1)[1], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
