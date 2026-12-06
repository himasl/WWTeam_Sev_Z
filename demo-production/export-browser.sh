#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname "$0")" && pwd)
assets=${DEMO_ASSETS:?Set DEMO_ASSETS to the directory of the browser recording}
ffmpeg=${FFMPEG:-ffmpeg}
ffprobe=${FFPROBE:-ffprobe}
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT

python3 - "$assets" "$staging" <<'PY'
import json
import sys
from pathlib import Path

assets, staging = map(lambda value: Path(value).resolve(), sys.argv[1:])
timeline = json.loads((assets / "browser-frames.json").read_text())
assert len(timeline) >= 100 and timeline[-1]["seconds"] >= 25
index = 0
for frame in range(900):
    while index + 1 < len(timeline) and timeline[index + 1]["seconds"] <= frame / 30:
        index += 1
    source = assets / "viewport" / timeline[index]["filename"]
    (staging / f"{frame:04d}.jpg").symlink_to(source)
PY

for spec in 'demo_browser.mp4:17' 'demo_browser_light.mp4:25'; do
  file=${spec%:*}
  quality=${spec##*:}
  "$ffmpeg" -hide_banner -loglevel error -y -framerate 30 -i "$staging/%04d.jpg" \
    -vf "scale=1920:1080:flags=lanczos:out_range=tv:out_color_matrix=bt709,format=yuv420p,setsar=1" \
    -frames:v 900 -an -color_range tv -colorspace bt709 -color_trc bt709 -color_primaries bt709 \
    -c:v libx264 -preset fast -crf "$quality" -profile:v high -level:v 4.0 -movflags +faststart "$staging/$file"
  "$ffprobe" -v error -count_frames -show_streams -show_format -of json "$staging/$file" > "$staging/$file.json"
  python3 "$src/verify.py" "$staging/$file" "$staging/$file.json"
  cp "$staging/$file" "$src/$file"
done

mkdir -p "$src/browser-control-frames"
names=(operations forecasts restrictions scenario results verification)
timestamps=(2.0 8.5 14.6 18.2 22.8 28.5)
for i in "${!names[@]}"; do
  "$ffmpeg" -hide_banner -loglevel error -y -ss "${timestamps[i]}" -i "$src/demo_browser.mp4" \
    -frames:v 1 -threads 1 "$src/browser-control-frames/${names[i]}.png"
done
