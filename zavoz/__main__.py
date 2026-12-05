"""Local command line entry point."""

import argparse
import json
from pathlib import Path

from .codec import decode, encode
from .domain import InvalidInput
from .examples import control, onward
from .planning import report


def main():
    parser = argparse.ArgumentParser(description="Evaluate candidate onward supply plans")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", choices=("control", "onward"))
    source.add_argument("--input", type=Path)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--time-limit", type=float, default=30)
    parser.add_argument("--skip-window", action="store_true")
    args = parser.parse_args()
    try:
        if args.input:
            problem = decode(json.loads(args.input.read_text(encoding="utf-8")))
        else:
            problem = control() if args.fixture == "control" else onward()
        output = encode(problem) if args.snapshot else json.dumps(
            report(problem, time_limit=args.time_limit, with_window=not args.skip_window),
            ensure_ascii=False, allow_nan=False, indent=2)
        if args.output:
            args.output.write_text(output+"\n", encoding="utf-8")
        else:
            print(output)
    except (InvalidInput, OSError, json.JSONDecodeError) as exc:
        parser.exit(2, f"Input error: {exc}\n")


if __name__ == "__main__":
    main()
