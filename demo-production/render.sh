#!/usr/bin/env bash
set -euo pipefail

src=$(cd "$(dirname "$0")" && pwd)
assets=${DEMO_ASSETS:-/tmp/zavoz-video-work/assets}
deps=${DEMO_DEPS:?Set DEMO_DEPS to an external directory with npm dependencies}
ffmpeg=${FFMPEG:-ffmpeg}
ffprobe=${FFPROBE:-ffprobe}
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
cp "$src/remotion/index.tsx" "$src/package.json" "$staging/"
ln -s "$deps/node_modules" "$staging/node_modules"
node --input-type=module - "$assets" "$staging/props.json" <<'JS'
import {readFileSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';
const [assets, output] = process.argv.slice(2);
const read = name => JSON.parse(readFileSync(resolve(assets, name), 'utf8'));
writeFileSync(output, JSON.stringify({shots: read('shots.json'), evidence: read('evidence.json')}));
JS

browser_flag=()
if [[ -n ${ZAVOZ_CHROMIUM:-} ]]; then
  browser_flag=("--browser-executable=$ZAVOZ_CHROMIUM")
fi
(
  cd "$staging"
  "$deps/node_modules/.bin/remotion" render index.tsx ZavozuByt render.mp4 \
    --props="$staging/props.json" --public-dir="$assets" --codec=h264 --crf=15 \
    --pixel-format=yuv420p --muted --concurrency="${DEMO_CONCURRENCY:-4}" \
    --skip-skills --log=warn "${browser_flag[@]}"
)

export_video() {
  local quality=$1 target=$2
  "$ffmpeg" -hide_banner -loglevel error -y -i "$staging/render.mp4" -map 0:v:0 -an \
    -vf "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p" \
    -color_range tv -colorspace bt709 -color_trc bt709 -color_primaries bt709 \
    -c:v libx264 -preset fast -crf "$quality" -profile:v high -level:v 4.0 \
    -movflags +faststart "$staging/$target"
}
export_video 16 demo_final.mp4
export_video 25 demo_final_light.mp4

for file in demo_final.mp4 demo_final_light.mp4; do
  "$ffprobe" -v error -count_frames -show_streams -show_format -of json "$staging/$file" > "$staging/$file.json"
  python3 "$src/verify.py" "$staging/$file" "$staging/$file.json"
  cp "$staging/$file" "$src/$file"
done

mkdir -p "$src/control-frames"
names=(operations forecast restrictions milp results verification final)
timestamps=(2.8 8.6 14.2 19.5 25.3 27.36 29.0)
for i in "${!names[@]}"; do
  "$ffmpeg" -hide_banner -loglevel error -y -ss "${timestamps[i]}" -i "$src/demo_final.mp4" \
    -frames:v 1 -threads 1 "$src/control-frames/${names[i]}.png"
done
