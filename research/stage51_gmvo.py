"""Reproduce the two public GMVO exports and audit their version before training."""

import argparse
from hashlib import sha256
from pathlib import Path
from urllib.error import URLError

from research.forecast_stage5 import write
from research.stage5_sources import GMVO_POSTS, fetch_gmvo, gmvo_series

EXPECTED = {
    "3446": "08d22a0b32e3e7e377ab865ee79f19b44e4ecb170fa354623033a7c3b0694dee",
    "3864": "c9e887ece7205e20ea49b06f6df7485cb4477f22a37995dbf337062c098fb4ae",
}


def audit_cache(cache):
    series, sources = gmvo_series(cache, 1)
    version = {}
    for code, station in GMVO_POSTS.items():
        digest = sha256((cache / f"level-{code}.csv").read_bytes()).hexdigest()
        version[station] = {
            "expected": EXPECTED[code], "observed": digest, "matches_stage5": digest == EXPECTED[code],
            "season_days": {str(year): sum(day.year == year for day in series[station].days)
                            for year in series[station].years},
        }
    return {
        "status": "verified" if all(row["matches_stage5"] for row in version.values())
                  else "upstream_revision_unreviewed",
        "sources": sources, "version_verification": version,
        "operational_cutoff_supported": False, "shared_vertical_datum_verified": False,
        "raw_redistribution": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    try:
        if args.download:
            fetch_gmvo(args.cache)
        data = audit_cache(args.cache)
    except (OSError, ValueError, URLError) as exc:
        write(args.out, {"status": "source_unavailable", "reason": str(exc)})
        parser.exit(1, f"GMVO source unavailable or invalid: {exc}\n")
    write(args.out, data)
    if data["status"] != "verified":
        parser.exit(1, "The exports are retained in the cache. Validate the new hashes before training.\n")
    print("Both GMVO exports match their stage-5 SHA-256 fingerprints.")


if __name__ == "__main__":
    main()
