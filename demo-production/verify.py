import json
import struct
import sys
from pathlib import Path

video, metadata = map(Path, sys.argv[1:])
report = json.loads(metadata.read_text())
assert len(report["streams"]) == 1, report["streams"]
stream = report["streams"][0]
expected = {
    "codec_type": "video",
    "codec_name": "h264",
    "codec_tag_string": "avc1",
    "width": 1920,
    "height": 1080,
    "pix_fmt": "yuv420p",
    "avg_frame_rate": "30/1",
    "nb_read_frames": "900",
}
assert {key: stream[key] for key in expected} == expected, stream
assert float(report["format"]["duration"]) == float(stream["duration"]) == 30
assert "mp4" in report["format"]["format_name"].split(",")

atoms = []
with video.open("rb") as file:
    size_on_disk = video.stat().st_size
    while file.tell() < size_on_disk:
        beginning = file.tell()
        size, atom = struct.unpack(">I4s", file.read(8))
        if size == 1:
            size, = struct.unpack(">Q", file.read(8))
        elif size == 0:
            size = size_on_disk - beginning
        assert file.tell() <= beginning + size <= size_on_disk
        atoms.append(atom)
        file.seek(beginning + size)
assert atoms.index(b"moov") < atoms.index(b"mdat"), atoms
print(f"{video.name}: 1920×1080, 30 fps, 900 frames, 30.000 s, H.264, yuv420p, no audio, faststart")
