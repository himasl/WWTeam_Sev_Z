"""Extract the two published Yana levels from the official 2026 RЕЧ-22 bulletin."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin
from urllib.request import urlopen


SITE = "https://www.albvvp.ru"
INDEX = SITE + "/activity/sudovoditelyam/north-bulletin/"
DATUM = ("https://xn--80adbch2buek4ak3i.xn--p1ai/uploads/"
         "rasporyajenie_rosmorrechflota_ot_30.12.2025_at-442-r.pdf#page=74")
INDEX_ROW = re.compile(
    r'<a href="([^"]+)" class="l-inherit l-hover-primary">РЕЧ-\s*(?:22\s*)?север[^<]+</a>\s*'
    r'</div>\s*<div class="t--1 c-text-secondary">(\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d)</div>'
)
PUBLISHED = re.compile(r'<div class="t--1 c-text-secondary mt-3 mt-md-0">(\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d)</div>')
PDF_LINK = re.compile(r'<a[^>]+href="(/activity/sudovoditelyam/download\.php\?element_id=\d+&amp;file_id=\d+)"[^>]*>Скачать')
PDF_HEADING = re.compile(
    r"РЕЧ\s*[-–]\s*22\s+север\s+([\dоОoO|lIЗб]{2}[.,][\d|lI]{2}[.,]\d{3}[\dб])"
    r"\s+УРОВНИ.{0,150}?р[ес]ка[\s,]+['’]?Я(?:н|1[I1])а\b",
    re.I | re.S,
)
DATE_OCR = str.maketrans("оОoO|lIЗзб,", "0000111336.")
END_OF_BLOCK = re.compile(r"р[ес]ка[\s.,]*(?:Сарта(?:н|ш|11)г|[ДдЩ]улгалаах)|ГЛУБИНЫ", re.I)
GAUGES = {
    "Усть-Куйга": re.compile(r"Усть\s*[-–]?\s*Куйга\s*(-?\d+)(?=\s|$)", re.I),
    "Нижнеянск": re.compile(r"Нижнеянск\s*(-?\d+)(?=\s|$)", re.I),
}
STATIONS = {"Усть-Куйга": "yana-ust-kuyga", "Нижнеянск": "yana-nizhneyansk"}


PDF_EXCEPTIONS = {
    # These stations are absent from the source PDFs on these dates.
    ("1f587574c05e7e839e512fac4555647008b35de29fb85c51c5e1f77c66412fe2", "Усть-Куйга"): None,
    ("c13f77b5487a7fb86a7ac74b028f74fbfd6cca6aef27179f345f99f3070834da", "Усть-Куйга"): None,
    # Values read from the plotted page image where the OCR layer was ambiguous.
    ("0a8d6943b5c66330c9f0713d96b5fe335a00d501e6184b87407c808154f03193", "Нижнеянск"): 207,
    ("14a7f1adc896bcc1f81f1abc3ddeb797518e46e973214359db8df0d2a30f2d0c", "Усть-Куйга"): 702,
    ("14a7f1adc896bcc1f81f1abc3ddeb797518e46e973214359db8df0d2a30f2d0c", "Нижнеянск"): 174,
    # The PDF shows 152; its text layer reads |52.
    ("5b49fdf998596cd9fa954212cefd9fd7c9b63f54411331d0b60541ed2a5d4218", "Нижнеянск"): 152,
    ("9e313da0b8696266f0efb74f3318e90c3ce6f62c91abd77000aa3ac83fe91834", "Нижнеянск"): 72,
    ("d8e3773c3bd8641de2053aa9d87102088b0a4ad4ab992c3ce5d6d39cb7a3e646", "Усть-Куйга"): 415,
    ("f4fbec4123b15430652fc36167b794d083a7138eed1663271fc2bf54e0b80c75", "Усть-Куйга"): 412,
    ("314651a39bced546088bba274c3386f7459bbb3a09e80092c4c6176abf52fe24", "Усть-Куйга"): 364,
}


def fetch(url, destination):
    if not destination.exists():
        with urlopen(url, timeout=16) as response:
            contents = response.read()
        destination.write_bytes(contents)
    return destination.read_bytes()


def extract(day, publication, detail_url, cache, *, include_metadata=False):
    filename = day.isoformat()
    publication_page = fetch(detail_url, cache / f"{filename}.html").decode("utf-8")
    page_stamp = PUBLISHED.findall(publication_page)
    pdf_paths = PDF_LINK.findall(publication_page)
    if len(page_stamp) != 1 or len(pdf_paths) != 1:
        raise ValueError(f"expected a unique publication date and PDF link: {page_stamp}, {pdf_paths}")
    if datetime.strptime(page_stamp[0], "%d.%m.%Y %H:%M:%S") != publication:
        raise ValueError("publication timestamp mismatch")
    pdf_url = urljoin(SITE, unescape(pdf_paths[0]))
    pdf_path = cache / f"{filename}.pdf"
    content = fetch(pdf_url, pdf_path)
    if not content.startswith(b"%PDF"):
        raise ValueError("attachment does not have a PDF signature")
    text = subprocess.run(["pdftotext", "-layout", str(pdf_path), "-"], check=True,
                          capture_output=True, encoding="utf-8", timeout=10).stdout
    heading = PDF_HEADING.search(text)
    if heading is None:
        raise ValueError("cannot identify the dated Yana level section in the attachment")
    observed = heading[1].translate(DATE_OCR)
    if datetime.strptime(observed, "%d.%m.%Y").date() != day:
        raise ValueError(f"level section date {observed} does not match the publication date")
    stop = END_OF_BLOCK.search(text, heading.end())
    if stop is None:
        raise ValueError("cannot find the end of the Yana level section")
    block = text[heading.end():stop.start()]
    report = {"date": filename, "source_url": detail_url, "pdf_url": pdf_url,
              "pdf_sha256": sha256(content).hexdigest(),
              "published_time_as_listed": publication.time().isoformat()}
    rows = []
    for name, gauge in GAUGES.items():
        numbers = gauge.findall(block)
        key = (report["pdf_sha256"], name)
        if key in PDF_EXCEPTIONS:
            value = PDF_EXCEPTIONS[key]
            if value is None:
                report.setdefault("missing_gauges", []).append(name)
                continue
            report.setdefault("visually_verified_ocr_corrections", {})[name] = value
        elif len(numbers) != 1:
            report.setdefault("unresolved_gauges", {})[name] = "expected one readable level"
            continue
        else:
            value = int(numbers[0])
        report.setdefault("observations_cm", {})[name] = value
        rows.append({
            "station": name,
            "observation_date": filename,
            "published_date": filename,
            "level_raw": value,
            "unit": "cm",
            "source_url": detail_url,
            "published_time_as_listed": report["published_time_as_listed"],
            "published_timezone": "unspecified",
            "observation_date_basis": "current levels in dated bulletin, exact reading time not stated",
            "unit_basis": "centimetres above station datum inferred from AT-442-r, not printed in bulletin",
            "unit_source_url": DATUM,
            "source_pdf_url": pdf_url,
            "source_pdf_sha256": report["pdf_sha256"],
        })
        if include_metadata:
            rows[-1].update(
                station_id=STATIONS[name],
                publication_precision="given_local_time_timezone_unspecified",
                observation_precision="date",
                vertical_datum="station_gauge_zero_as_inferred_from_navigation_table",
                source_revision="as_retrieved_no_revision_history",
                verification_status="visually_corrected" if key in PDF_EXCEPTIONS else "parsed_with_provenance",
            )
    return rows, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 8, 17))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 9, 14))
    parser.add_argument("--output", type=Path, default=Path("rech22-aug17-sep14.csv"))
    parser.add_argument("--cache", type=Path, default=Path("rech22-cache"))
    parser.add_argument("--audit", type=Path, help="override the audit output path")
    parser.add_argument("--include-metadata", action="store_true", help="include extended source metadata")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    args.cache.mkdir(parents=True, exist_ok=True)
    index_page = fetch(INDEX, args.cache / "index.html").decode("utf-8")
    listed = {}
    for link, date_value in INDEX_ROW.findall(index_page):
        publication = datetime.strptime(date_value, "%d.%m.%Y %H:%M:%S")
        day = publication.date()
        if args.start <= day <= args.end:
            if day in listed:
                raise ValueError(f"multiple bulletins listed on {day}")
            listed[day] = (publication, urljoin(SITE, unescape(link)))

    def collect(day):
        if day not in listed:
            return [], {"date": day.isoformat(), "error": "index has no matching published entry"}
        publication, url = listed[day]
        try:
            return extract(day, publication, url, args.cache, include_metadata=args.include_metadata)
        except (ValueError, OSError, subprocess.SubprocessError) as err:
            return [], {"date": day.isoformat(), "source_url": url, "error": str(err)}

    days = [args.start + timedelta(days=index) for index in range((args.end - args.start).days + 1)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(collect, days))
    rows = [row for result, _ in results for row in result]
    notes = [note for _, note in results]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if rows:
        with args.output.open("w", newline="", encoding="utf-8") as file:
            csv_writer = csv.DictWriter(file, fieldnames=rows[0].keys(), lineterminator="\n")
            csv_writer.writeheader()
            csv_writer.writerows(rows)
    audit = args.audit or args.output.with_suffix(".audit.json")
    audit.parent.mkdir(parents=True, exist_ok=True)
    periods = [datetime.strptime(value, "%d.%m.%Y %H:%M:%S").year for _, value in INDEX_ROW.findall(index_page)]
    result = {
        "index": INDEX,
        "index_sha256": sha256(index_page.encode()).hexdigest(),
        "requested": [args.start.isoformat(), args.end.isoformat()],
        "index_entries_by_year": dict(sorted(Counter(periods).items())),
        "indexed_dates_in_range": len(listed),
        "pdfs_with_validated_header_and_date": sum("pdf_sha256" in note for note in notes),
        "observations_by_station": dict(Counter(row["station"] for row in rows)),
        "csv_sha256": sha256(args.output.read_bytes()).hexdigest() if rows else None,
        "pdfs": notes,
    }
    audit.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows from {len({row['observation_date'] for row in rows})} of {len(days)} dates")
    for item in notes:
        if "error" in item or "unresolved_gauges" in item:
            print(item)


if __name__ == "__main__":
    main()
