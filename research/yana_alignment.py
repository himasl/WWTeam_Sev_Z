"""Reproduce an approximate display line from the archived ODbL centerline."""

from hashlib import sha256
import json
from math import cos, hypot, radians
from pathlib import Path

SOURCE_SHA = "7009d7c6e05b8fc4ce2fdcc33f8c21e9401754e40094f043b0c3c05670959116"


def clip(graph, raw):
    if sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("unexpected source revision")
    points = {f["id"]: f["geometry"]["coordinates"] for f in graph["features"]
              if f["properties"]["kind"] == "node"}
    centerline = max(json.loads(raw)["coordinates"], key=len)

    def near(point):
        lon, lat = point
        return min(range(len(centerline)), key=lambda i: hypot(
            (centerline[i][0]-lon)*cos(radians(lat)), centerline[i][1]-lat
        ))

    for feature in graph["features"]:
        props = feature["properties"]
        if props.get("geometry_kind") == "approximate":
            begin, end = near(points[props["from"]]), near(points[props["to"]])
            if begin == end:
                raise ValueError("identical centerline anchors")
            segment = centerline[min(begin,end):max(begin,end)+1]
            feature["geometry"] = {"type": "LineString", "coordinates":
                                   segment if begin < end else segment[::-1]}
    return graph


def main():
    root = Path("data/yana")
    data = clip(json.loads((root/"map.geojson").read_text()),
                (root/"raw/yana-waterwaymap.geojson").read_bytes())
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
