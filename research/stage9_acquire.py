"""Rebuild the attributed Stage 9 sample and optionally verify the original RECH-22 PDFs."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, time
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from urllib.parse import urlparse
from urllib.request import urlopen


DATA = Path(__file__).resolve().parents[1] / "data" / "yana" / "stage9"
INPUT_SCHEMA = "zavoz.stage9.source-facts.v1"
OUTPUT_SCHEMA = "zavoz.stage9.supplementary-observations.v1"


def _https(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        raise ValueError(f"expected a public HTTPS source URL: {url}")
    return url


def _number(value: int | float) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def _source_pdf(bulletin: dict, pdf_dir: Path | None, fetch_pdfs: bool) -> None:
    if pdf_dir is not None:
        iso_date = bulletin["date"]
        source = pdf_dir / f"{iso_date}.pdf"
        if not source.is_file():
            source = pdf_dir / f"{iso_date[-2:]}.pdf"
        payload = source.read_bytes()
    elif fetch_pdfs:
        with urlopen(bulletin["pdf_url"], timeout=20) as response:
            payload = response.read(20_000_001)
        if len(payload) > 20_000_000:
            raise ValueError(f"attachment too large for {bulletin['date']}")
    else:
        return
    if not payload.startswith(b"%PDF-") or sha256(payload).hexdigest() != bulletin["sha256"]:
        raise ValueError(f"PDF type or SHA-256 differs for {bulletin['date']}")


def build(fixture: bytes, *, pdf_dir: Path | None = None, fetch_pdfs: bool = False) -> dict:
    document = json.loads(fixture)
    if document["schema"] != INPUT_SCHEMA:
        raise ValueError("unsupported input schema")
    start, end = (date.fromisoformat(document[key]) for key in ("start_date", "end_date"))

    def within_period(value: str) -> date:
        day = date.fromisoformat(value)
        if not start <= day <= end:
            raise ValueError(f"date outside acquisition period: {value}")
        return day

    dimension_unit_source_url = _https(document["dimension_unit_source_url"])
    records = []
    for bulletin in document["bulletins"]:
        day = within_period(bulletin["date"]).isoformat()
        local_time = time.fromisoformat(bulletin["publication_time"])
        if (
            local_time.tzinfo is not None
            or not re.fullmatch(r"[a-f0-9]{64}", bulletin["sha256"])
            or type(bulletin["page"]) is not int
            or bulletin["page"] < 1
        ):
            raise ValueError(f"invalid bulletin source metadata for {day}")
        pdf_url = _https(bulletin["pdf_url"])
        card_url = _https(bulletin["card_url"])
        if urlparse(pdf_url).hostname != "www.albvvp.ru":
            raise ValueError(f"invalid RECH-22 publisher for {day}")
        _source_pdf(bulletin, pdf_dir, fetch_pdfs)
        source = {
            "observed_date": day, "published_date": day,
            "published_time_as_listed": local_time.isoformat(),
            "published_timezone": "unspecified", "source_url": card_url,
            "source_pdf_url": pdf_url, "source_pdf_sha256": bulletin["sha256"],
            "source_page": bulletin["page"],
            "source_organization": "ФБУ «Администрация Ленского бассейна»",
            "provenance": "reported_observation",
            "verification_status": "visually_transcribed",
        }
        for station_id, station, temperature in bulletin["temperature_c"]:
            if not _number(temperature):
                raise ValueError(f"invalid water temperature at {station} on {day}")
            records.append({
                **source, "kind": "water_temperature", "entity_id": station_id,
                "station": station, "value": temperature, "unit": "degC",
            })
        for reach_id, reach, cross_section, depth, width in bulletin["channel_dimensions"]:
            if any(not _number(value) or value <= 0 for value in (depth, width)):
                raise ValueError(f"invalid reported dimensions for {cross_section} on {day}")
            records.append({
                **source, "kind": "channel_dimensions", "entity_id": reach_id, "reach": reach,
                "cross_section": cross_section, "depth_cm": depth, "width_m": width,
                "unit_source_url": dimension_unit_source_url,
            })
    for notice in document["road_notices"]:
        effective = within_period(notice["effective_date"])
        published = notice["published_date"]
        if published and within_period(published) < effective:
            raise ValueError(f"publication precedes the recorded event for {notice['id']}")
        if notice["status"] not in {"open", "closed", "restricted"}:
            raise ValueError(f"invalid road status for {notice['id']}")
        mass = notice.get("gross_mass_limit_t")
        reported_limit = notice.get("reported_limit_t")
        spacing = notice.get("min_spacing_m")
        if notice["status"] == "closed" and (mass is not None or reported_limit is not None):
            raise ValueError(f"closed road has a mass limit for {notice['id']}")
        if any(value is not None and (not _number(value) or value <= 0)
               for value in (mass, reported_limit, spacing)):
            raise ValueError(f"invalid road limit for {notice['id']}")
        km_from, km_to = (notice.get(key) for key in ("km_from_m", "km_to_m"))
        if (km_from is not None or km_to is not None) and (
            not _number(km_from) or not _number(km_to) or not 0 <= km_from < km_to
        ):
            raise ValueError(f"invalid road extent for {notice['id']}")
        _https(notice["source_url"])
        if "item_url" in notice:
            _https(notice["item_url"])
        records.append({
            **{key: value for key, value in notice.items() if key != "id"},
            "kind": "road_status", "entity_id": notice["id"],
            "provenance": "official_statement", "verification_status": "source_text_checked",
        })

    def record_key(record: dict) -> tuple[str, ...]:
        return (record.get("observed_date") or record["effective_date"], record["kind"],
                record["entity_id"], record.get("cross_section", ""))

    if len({record_key(row) for row in records}) != len(records):
        raise ValueError("duplicate observation or road notice")
    records.sort(key=record_key)
    return {
        "schema": OUTPUT_SCHEMA, "start_date": start.isoformat(), "end_date": end.isoformat(),
        "source_facts_sha256": sha256(fixture).hexdigest(),
        "counts": dict(sorted(Counter(row["kind"] for row in records).items())),
        "records": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=DATA / "source_facts.json")
    parser.add_argument("--output", type=Path, default=DATA / "supplementary_observations.json")
    parser.add_argument("--verify", action="store_true", help="compare against the existing output")
    original = parser.add_mutually_exclusive_group()
    original.add_argument("--pdf-dir", type=Path, help="verify original PDFs named YYYY-MM-DD.pdf or DD.pdf")
    original.add_argument("--fetch-pdfs", action="store_true", help="retrieve and verify the two cited PDFs")
    args = parser.parse_args()
    try:
        result = build(args.fixture.read_bytes(), pdf_dir=args.pdf_dir, fetch_pdfs=args.fetch_pdfs)
        payload = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode()
        if args.verify:
            if args.output.read_bytes() != payload:
                raise ValueError("generated observations differ from the existing output")
        else:
            args.output.write_bytes(payload)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"stage9_acquire: {exc}\n")
    print(json.dumps(result["counts"], ensure_ascii=False))


if __name__ == "__main__":
    main()
