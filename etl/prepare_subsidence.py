"""Turn UNR NGL MIDAS velocities into data/raw/subsidence/subsidence_points.csv.

Each station's single MIDAS vertical velocity is repeated for every year 2016-2025.
rate_cm_yr is positive for sinking. Standard library only.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "raw" / "subsidence" / "midas_velocities.txt"
TARGET = ROOT / "data" / "raw" / "subsidence" / "subsidence_points.csv"
DISTRICTS = ROOT / "data" / "processed" / "districts.geojson"

YEARS = range(2016, 2026)
PADDING_DEG = 0.3


def district_bounds(path: Path) -> tuple[float, float, float, float]:
    lons, lats = [], []

    def walk(node) -> None:
        if isinstance(node[0], (int, float)):
            lons.append(node[0])
            lats.append(node[1])
        else:
            for child in node:
                walk(child)

    for feature in json.loads(path.read_text(encoding="utf-8"))["features"]:
        walk(feature["geometry"]["coordinates"])
    return min(lons), min(lats), max(lons), max(lats)


def read_midas(path: Path) -> list[dict]:
    stations = []
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            col = line.split()
            if not col:
                continue
            if len(col) < 26:
                raise ValueError(f"{path}:{number} has {len(col)} columns, expected at least 26")
            stations.append({
                "station": col[0],
                # Decimal years of the first and last observation, for verification.
                "first": float(col[2]),
                "last": float(col[3]),
                "lon": round(((float(col[25]) + 180) % 360) - 180, 6),
                "lat": round(float(col[24]), 6),
                # "+ 0.0" turns -0.0 into 0.0.
                "rate_cm_yr": round(-float(col[10]) * 100, 4) + 0.0,
            })
    return stations


def main() -> None:
    minx, miny, maxx, maxy = district_bounds(DISTRICTS)
    minx, miny = minx - PADDING_DEG, miny - PADDING_DEG
    maxx, maxy = maxx + PADDING_DEG, maxy + PADDING_DEG

    stations = read_midas(SOURCE)
    matched = sorted(
        (s for s in stations if minx <= s["lon"] <= maxx and miny <= s["lat"] <= maxy),
        key=lambda s: s["station"],
    )
    if not matched:
        raise SystemExit("No MIDAS stations inside the padded district bounding box")

    with TARGET.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, ["lon", "lat", "year", "rate_cm_yr"],
            extrasaction="ignore", lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows({**s, "year": year} for year in YEARS for s in matched)

    print(f"Bounding box (+{PADDING_DEG} deg): lon {minx:.3f} to {maxx:.3f}, lat {miny:.3f} to {maxy:.3f}")
    print(f"Matched {len(matched)} of {len(stations)} stations (rate_cm_yr: positive = sinking)\n")
    print(f"{'station':<8}{'lon':>12}{'lat':>12}{'rate_cm_yr':>12}  data span")
    for s in matched:
        print(f"{s['station']:<8}{s['lon']:>12.6f}{s['lat']:>12.6f}{s['rate_cm_yr']:>12.4f}"
              f"  {s['first']:.2f}-{s['last']:.2f}")
    print(f"\nWrote {len(matched) * len(YEARS)} rows to {TARGET}")


if __name__ == "__main__":
    main()
