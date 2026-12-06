#!/usr/bin/env python3
"""Extract Yana reach depths from SHA-verified official RECH-22 PDFs."""

from __future__ import annotations

import argparse
import csv
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pypdf import PdfReader


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "research/results_stage5_1/bulletin-acquisition.json"
DEFAULT_OUTPUT = ROOT / "research/results_extended_season/rech22_depth_width_2026_all.csv"
DEFAULT_AUDIT = ROOT / "research/results_extended_season/rech22_depth_width_2026_audit.json"
DEFAULT_CACHE = Path.home() / ".cache/rech22-depth-width-2026"
ROUTES = (
    (
        "batagay-adycha",
        "Батагай — устье р. Адыча",
        re.compile(r"Батагай\s*[-–—]\s*у\.?\s*р\.?\s*Адыча", re.I),
    ),
    (
        "adycha-ust-kuyga",
        "устье р. Адыча — Усть-Куйга",
        re.compile(r"у\.?\s*р\.?\s*Адыча\s*[-–—]\s*Усть\s*[-–—]\s*Куйга", re.I),
    ),
    (
        "ust-kuyga-severny",
        "Усть-Куйга — Северный",
        re.compile(r"Усть\s*[-–—]\s*Куйга\s*[-–—]\s*Северн\w*", re.I),
    ),
    (
        "severny-nizhneyansk",
        "Северный — Нижнеянск",
        re.compile(r"Северн\w*\s*[-–—]\s*Ниж[нu]еянск", re.I),
    ),
    (
        "nizhneyansk-udey",
        "Нижнеянск — Уэдей",
        re.compile(r"Ниж[нu]еянск\s*[-–—]\s*Уэдей", re.I),
    ),
    (
        "udey-yana-gulf",
        "Уэдей — залив Янский",
        re.compile(r"Уэдей\s*[-–—*]\s*[\w.]*?\s*Янск\w*", re.I),
    ),
)
DEPTH_WIDTH = re.compile(
    r"(?:(св[ыь]ше|более|>)\s*)?([0-9|lItTЗзОобБ]{2,3})"
    r"\s*(?:[.,`~\\]{0,4})\s*[\/|lI]\s*([0-9|lItTЗзОобБ]{1,3})",
    re.I,
)
SECTION_END = re.compile(
    r"река\s*Индигирка|река\s*Колыма|Внимание\s+работа",
    re.I,
)
OCR_DIGITS = str.maketrans({
    "|": "1", "l": "1", "I": "1", "t": "1", "T": "1", "З": "3", "з": "3",
    "О": "0", "о": "0", "б": "6", "Б": "6",
})

FIELDS = (
    "bulletin_date",
    "published_date",
    "published_time_as_listed",
    "published_timezone",
    "reach_id",
    "reach",
    "sounding_location",
    "depth_relation",
    "depth_cm",
    "width_m",
    "extraction_status",
    "source_excerpt",
    "source_pdf_url",
    "source_pdf_sha256",
    "page",
    "depth_valid_date_basis",
    "text_extraction",
)


def _read_manifest(path: Path, start: date, end: date) -> list[dict]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    entries = manifest.get("pdfs")
    if not isinstance(entries, list):
        raise ValueError(f"manifest has no PDF list: {path}")
    selected = [entry for entry in entries if start <= date.fromisoformat(entry["date"]) <= end]
    dates = [entry["date"] for entry in selected]
    if len(dates) != len(set(dates)):
        raise ValueError("manifest contains duplicate bulletin dates in requested range")
    if not selected:
        raise ValueError("manifest has no bulletins in requested range")
    return sorted(selected, key=lambda entry: entry["date"])


def _get_pdf(entry: dict, cache: Path) -> bytes:
    day = entry["date"]
    expected_hash = entry["pdf_sha256"]
    cached = cache / f"{day}.pdf"
    if cached.exists():
        content = cached.read_bytes()
    else:
        request = Request(
            entry["pdf_url"],
            headers={"User-Agent": "Yana RECH-22 research archive extractor/1.0"},
        )
        for attempt in range(3):
            try:
                with urlopen(request, timeout=40) as response:
                    content = response.read()
                break
            except HTTPError as error:
                if error.code not in {500, 502, 503, 504} or attempt == 2:
                    raise
                time.sleep(2 ** attempt)
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        if not content.startswith(b"%PDF"):
            raise ValueError(f"{day}: source attachment is not a PDF")
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, prefix=f"{day}.", suffix=".tmp",
                                         delete=False) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        temporary_path.replace(cached)
    observed_hash = sha256(content).hexdigest()
    if observed_hash != expected_hash:
        raise ValueError(
            f"{day}: PDF SHA-256 mismatch; expected {expected_hash}, got {observed_hash}"
        )
    return content


def _empty_row(entry: dict, reach_id: str, reach: str, status: str, page: int | None) -> dict:
    return {
        "bulletin_date": entry["date"],
        "published_date": entry["date"],
        "published_time_as_listed": entry.get("published_time_as_listed", ""),
        "published_timezone": "unspecified",
        "reach_id": reach_id,
        "reach": reach,
        "sounding_location": "",
        "depth_relation": "",
        "depth_cm": "",
        "width_m": "",
        "extraction_status": status,
        "source_excerpt": "",
        "source_pdf_url": entry["pdf_url"],
        "source_pdf_sha256": entry["pdf_sha256"],
        "page": page or "",
        "depth_valid_date_basis": "bulletin date; sounding time/date not separately stated",
        "text_extraction": "pypdf 7.2.0 text layer; no OCR",
    }


def extract_bulletin(entry: dict, content: bytes) -> list[dict]:
    reader = PdfReader(BytesIO(content))
    for page_number, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        heading = re.search(r"ГЛУБИНЫ", text, re.I)
        if heading is None:
            continue
        section = text[heading.end():]
        end = SECTION_END.search(section)
        if end:
            section = section[:end.start()]

        route_hits = []
        cursor = 0
        for route_index, (_, _, pattern) in enumerate(ROUTES):
            match = pattern.search(section, cursor)
            if match:
                route_hits.append((match.start(), route_index, match))
                cursor = match.end()
        route_hits.sort(key=lambda hit: hit[0])

        rows = []
        found_by_index = {route_index: (position, match)
                          for position, route_index, match in route_hits}
        for route_index, (reach_id, reach, _) in enumerate(ROUTES):
            if route_index not in found_by_index:
                rows.append(_empty_row(entry, reach_id, reach, "not_listed", page_number))
                continue
            start, route_match = found_by_index[route_index]
            following = [position for position, _, _ in route_hits if position > start]
            stop = min(following, default=min(len(section), route_match.end() + 80))
            excerpt = section[start:stop]
            value = DEPTH_WIDTH.search(excerpt)
            if value is None:
                row = _empty_row(entry, reach_id, reach, "unparsed", page_number)
                row["source_excerpt"] = re.sub(r"\s+", " ", excerpt).strip()
                rows.append(row)
                continue
            sounding = excerpt[route_match.end() - start:value.start()].strip(" \t\r\n-–—,.;:")
            depth_cm = int(value.group(2).translate(OCR_DIGITS))
            width_m = int(value.group(3).translate(OCR_DIGITS))
            relation = ">" if value.group(1) else "="
            rows.append({
                **_empty_row(entry, reach_id, reach, "parsed", page_number),
                "sounding_location": re.sub(r"\s+", " ", sounding),
                "depth_relation": relation,
                "depth_cm": depth_cm,
                "width_m": width_m,
                "source_excerpt": re.sub(r"\s+", " ", excerpt).strip(),
            })
        return rows
    return [
        _empty_row(entry, reach_id, reach, "no_depth_section", None)
        for reach_id, reach, _ in ROUTES
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 5, 27))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 10, 11))
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--audit", type=Path, default=DEFAULT_AUDIT)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--pause-seconds", type=float, default=1.0)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be on or before --end")
    if args.pause_seconds < 0:
        parser.error("--pause-seconds must not be negative")

    entries = _read_manifest(args.manifest, args.start, args.end)
    all_rows = []
    pdf_records = []
    previous_download = False
    for entry in entries:
        cache_file = args.cache / f"{entry['date']}.pdf"
        if not cache_file.exists() and previous_download and args.pause_seconds:
            time.sleep(args.pause_seconds)
        content = _get_pdf(entry, args.cache)
        previous_download = True
        rows = extract_bulletin(entry, content)
        all_rows.extend(rows)
        pdf_records.append({
            "date": entry["date"],
            "pdf_url": entry["pdf_url"],
            "expected_sha256": entry["pdf_sha256"],
            "observed_sha256": sha256(content).hexdigest(),
            "page_count": len(PdfReader(BytesIO(content)).pages),
            "depth_section_rows": sum(row["extraction_status"] == "parsed" for row in rows),
            "unparsed_reaches": [row["reach_id"] for row in rows
                                 if row["extraction_status"] == "unparsed"],
        })
        print(f"{entry['date']}: "
              f"{sum(row['extraction_status'] == 'parsed' for row in rows)}/"
              f"{len(ROUTES)} reaches parsed")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(all_rows)
    status_counts = {}
    reach_counts = {}
    for row in all_rows:
        status_counts[row["extraction_status"]] = status_counts.get(row["extraction_status"], 0) + 1
        if row["extraction_status"] == "parsed":
            reach_counts[row["reach_id"]] = reach_counts.get(row["reach_id"], 0) + 1
    audit = {
        "source_manifest": str(args.manifest),
        "source_index": json.loads(args.manifest.read_text(encoding="utf-8"))["index"],
        "requested": [args.start.isoformat(), args.end.isoformat()],
        "bulletins_processed": len(entries),
        "rows_written": len(all_rows),
        "status_counts": status_counts,
        "parsed_rows_by_reach": reach_counts,
        "csv_sha256": sha256(args.output.read_bytes()).hexdigest(),
        "parser": "pypdf 7.2.0 text layer; pattern extraction; no OCR",
        "pdfs": pdf_records,
    }
    args.audit.parent.mkdir(parents=True, exist_ok=True)
    args.audit.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    print(f"wrote {len(all_rows)} reach/date rows; statuses={status_counts}")
    return 2 if status_counts.get("unparsed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
