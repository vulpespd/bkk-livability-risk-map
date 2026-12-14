"""Extract land-subsidence measurements from the four source papers in data/raw/land/.

Outputs (data/interim/, not committed):
    extracted_subsidence_studies.csv   one row per published measurement
    district_subsidence_reference.csv  one row per district with direct evidence

All rates are cm/yr with positive = sinking. Uplift is kept as a negative rate and
flagged is_uplift.

The 28-benchmark table is parsed from the PDF. Other values come from Thai prose,
tables and figures that do not survive text extraction, so they are transcribed
here. Needs `pdftotext` (poppler; bundled with Git for Windows).

Run from the project root:  python -m etl.extract_subsidence_studies
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point

ROOT = Path(__file__).resolve().parents[1]
LAND_DIR = ROOT / "data" / "raw" / "land"
INTERIM_DIR = ROOT / "data" / "interim"
DISTRICTS_PATH = ROOT / "data" / "processed" / "districts.geojson"

NCCE19 = "Final_NCCE19.pdf"
GTE44 = "GTE44_670.pdf"
SGI14 = "phumiphan,+SGI14_Full+Paper.pdf"
DGR55 = next(LAND_DIR.glob("e0b8a3*.pdf"), LAND_DIR / "DGR_2555.pdf").name

# Benchmark positions digitised from NCCE19 Figure 5 (p. 6), georeferenced against
# the district boundaries. Expected error is a few hundred metres. PD.36 and
# กทม.366 / 115 / 450 / 415 are in the table but not labelled on the figure.
BENCHMARK_LONLAT = {
    "BM.46": (100.6032, 13.9903), "BM.15": (100.6090, 13.9484),
    "กทม.313": (100.6000, 13.9413), "กทม.315": (100.6176, 13.9335),
    "กทม.257": (100.5885, 13.8724), "BM.16": (100.6306, 13.8656),
    "BM.48": (100.7418, 13.9323), "BM.56": (100.8137, 13.9287),
    "BM.28": (100.7246, 13.8144), "กทม.216": (100.5507, 13.8140),
    "PD.34": (100.5538, 13.8083), "กทม.210": (100.5351, 13.7884),
    "กทม.215": (100.5475, 13.7928), "BM.18": (100.6412, 13.7744),
    "BM.8": (100.5236, 13.7337), "กทม.124": (100.5346, 13.7286),
    "กทม.160": (100.6255, 13.7132), "กทม.157": (100.6362, 13.7173),
    "BM.20": (100.7707, 13.7271), "PD.38": (100.7789, 13.7072),
    "PD.10": (100.5156, 13.6678), "BM.30": (100.6992, 13.6097),
    "DMR.83": (100.6780, 13.5206),
}
# A benchmark closer than this to another district is flagged for review.
EDGE_TOLERANCE_M = 300

# Evidence tiers for the district reference table (lower is stronger).
POINT, ZONE, CLUSTER = 1, 2, 3


def pdf_text(name: str) -> str:
    tool = shutil.which("pdftotext")
    if tool is None:
        raise SystemExit("pdftotext not found (install poppler or Git for Windows)")
    result = subprocess.run(
        [tool, "-layout", "-enc", "UTF-8", str(LAND_DIR / name), "-"],
        capture_output=True, check=True,
    )
    return result.stdout.decode("utf-8", errors="replace")


def verify(text: str, name: str, *literals: str) -> None:
    """Fail if a transcribed number is no longer in the source PDF."""
    missing = [value for value in literals if value not in text]
    if missing:
        raise ValueError(f"{name}: expected values not found: {missing}")


def record(source, period, method, station, rate, low=None, high=None, note="",
           *, district_id=None, tier=None, kind="station", confidence=""):
    low = rate if low is None else low
    high = rate if high is None else high
    return {
        "source_file": source, "study_period": period, "measurement_method": method,
        "station_or_area_name": station, "depth_or_foundation_note": note,
        "subsidence_rate_cm_yr": None if rate is None else round(rate, 4),
        "min_cm_yr": None if low is None else round(low, 4),
        "max_cm_yr": None if high is None else round(high, 4),
        "record_type": kind, "is_uplift": rate is not None and rate < 0,
        "district_id": district_id, "evidence_tier": tier,
        "location_confidence": confidence,
    }


def span(source, period, method, station, low, high, note="", **extra):
    """A published range, represented by its midpoint."""
    return record(source, period, method, station, (low + high) / 2, low, high, note, **extra)


def ncce19_rows(districts_m: gpd.GeoDataFrame) -> list[dict]:
    text = pdf_text(NCCE19)
    table = re.findall(
        r"^\s*\d{1,2}\s+((?:BM|DMR|PD|กทม)\.\d+)\s+(-\d+\.\d)\s+(-\d+\.\d)", text, re.M
    )
    if len(table) != 28 or len({name for name, *_ in table}) != 28:
        raise ValueError(f"{NCCE19}: expected 28 benchmarks, parsed {len(table)}")

    rows = []
    for name, levelling, insar in table:
        district_id, confidence, note = None, "not located", "p.6 Table 2"
        if name in BENCHMARK_LONLAT:
            point = gpd.GeoSeries([Point(BENCHMARK_LONLAT[name])], crs=4326).to_crs(32647)[0]
            distance = districts_m.distance(point)
            district_id = districts_m.district_id[distance.idxmin()]
            near = distance[(distance < EDGE_TOLERANCE_M)].drop(distance.idxmin(), errors="ignore")
            confidence = "map, near boundary" if len(near) else "map"
        for method, value in (("Leveling", levelling), ("InSAR", insar)):
            rows.append(record(
                NCCE19, "2009-2012", method, name, -float(value) / 10, note=note,
                district_id=district_id, tier=POINT if district_id else None,
                confidence=confidence,
            ))

    verify(text, NCCE19, "20-23", "15-18")
    zone = dict(method="InSAR", note="p.1/p.5: published zone rate for parts of the area",
                tier=ZONE, kind="zone", confidence="named district")
    for station, district_id in (("อำเภอลำลูกกา", "1306"), ("อำเภอเมืองสมุทรปราการ", "1101")):
        rows.append(span(NCCE19, "2009-2012", station=station, low=2.0, high=2.3,
                         district_id=district_id, **zone))
    for station, district_id in (("อำเภอเมืองปทุมธานี", "1301"), ("เขตหนองจอก", "1003")):
        rows.append(span(NCCE19, "2009-2012", station=station, low=1.5, high=1.8,
                         district_id=district_id, **zone))
    rows.append(record(NCCE19, "2009-2012", "InSAR", "กรุงเทพฯ ชั้นใน", 0.5, None, 0.5,
                       "upper bound (around 5 mm/yr or less); districts not listed",
                       kind="zone"))
    return rows


def gte44_rows() -> list[dict]:
    text = pdf_text(GTE44)
    verify(text, GTE44, "-1.273565", "-1.429939", "0.193487", "-1.623426", "13.308")
    soil = ("Soft Clay 0-15 m, Stiff Clay 15-20 m, First Sand 20-30 m, "
            "Hard Clay 30-45 m, Second Sand 45-60 m")
    estate = dict(source=GTE44, period="2018-2019", method="InSAR")
    lkb = "นิคมอุตสาหกรรมลาดกระบัง"
    return [
        record(**estate, station=f"{lkb} (S_total)", rate=0.1274, note=soil,
               district_id="1011", tier=POINT, confidence="named district"),
        record(**estate, station=f"{lkb} (S_20)", rate=0.1430, note="20 m pile foundations",
               kind="foundation", district_id="1011", confidence="named district"),
        record(**estate, station=f"{lkb} (S_40)", rate=-0.0193,
               note="40 m pile foundations; uplift", kind="foundation",
               district_id="1011", confidence="named district"),
        record(**estate, station=f"{lkb} (S_20 - S_40)", rate=0.1623,
               note="differential between 20 m and 40 m depth", kind="differential",
               district_id="1011", confidence="named district"),
        record(GTE44, "23 weeks, c. 2019", "GNSS", "SBKK (กรมแผนที่ทหาร)", None,
               note="13.308 mm/yr vertical; direction not stated and piling was under way "
                    "nearby, so no rate is assigned", kind="unusable"),
    ]


def sgi14_rows() -> list[dict]:
    text = pdf_text(SGI14)
    verify(text, SGI14, "-4.81", "0.27", "-16.11", "-3.27", "-33.13", "32.79")
    common = dict(source=SGI14, period="2018-2021", method="InSAR")
    return [
        span(**common, station="ม.ราชภัฏนครปฐม (200 m radius)", low=-0.027, high=0.481,
             note="114 points; foundations about 10-20 m; midpoint of range",
             district_id="7301", tier=POINT, confidence="named district"),
        span(**common, station="สถานีบางโทรัด (200 m radius)", low=0.327, high=1.611,
             note="87 points; foundations about 5-30 m; midpoint of range",
             district_id="7401", tier=POINT, confidence="named district"),
        span(**common, station="จังหวัดนครปฐมและสมุทรสาคร", low=-3.279, high=3.313,
             note="extreme pixel values over both provinces, not an area mean", kind="region"),
    ]


def dgr_rows() -> list[dict]:
    # The text layer scrambles these pages, so values were read from the page images.
    common = dict(source=DGR55, method="Leveling")
    rows = []

    # Table 3 (p. 21 of the report), as printed. The report's prose gives some of
    # these figures under different compass sectors; the table is used here.
    sectors = ("ด้านทิศเหนือ", "ด้านทิศตะวันออก", "ด้านทิศตะวันตก", "ตอนกลาง")
    table3 = {
        "1978-1982": (10.0, 0.9, 5.5, 4.1), "1983-1987": (5.5, 2.0, 0.1, 0.8),
        "1988-1992": (1.9, 2.2, 0.5, 1.0), "1993-1997": (2.9, 2.4, 0.4, 1.5),
        "1998-2002": (1.4, 0.4, 0.4, 0.9), "2003-2005": (1.5, 2.4, 1.5, 2.4),
    }
    for period, values in table3.items():
        for sector, value in zip(sectors, values):
            rows.append(record(**common, period=period, station=f"กรุงเทพฯ {sector}",
                               rate=value, note="Table 3", kind="region"))
    for sector, high in zip(sectors, (2.0, 2.0, 3.0, 1.0)):
        rows.append(record(**common, period="2006-2010", station=f"กรุงเทพฯ {sector}",
                           rate=None, high=high, note="Table 3: published as a range starting '<1.0'",
                           kind="region"))

    # Share of compaction in the 0-50 m layer (Figure 12); not a rate.
    for station, share, district_id in (
        ("สถานีจุฬาลงกรณ์มหาวิทยาลัย", "93.7%", "1007"),
        ("ศาลากลางจังหวัดสมุทรสาคร", "74.8%", "7401"),
    ):
        rows.append(record(**common, period="2009 study", station=station, rate=None,
                           note=f"0-50 m layer share of total compaction: {share}",
                           kind="compaction_share", district_id=district_id))

    # Cumulative subsidence 2006-2010, converted to a mean rate over 5 years.
    clusters = {
        (5.0, 13.0): ["1021", "1024", "1036", "1003", "7306", "7401", "7403",
                      "1103", "1101", "1102", "1301", "1303", "1306"],
        (3.0, 5.0): ["7301", "7307", "7402", "7401", "1305", "1302", "1303",
                     "1011", "1021", "1023", "1101", "1103"],
    }
    for (low, high), ids in clusters.items():
        for district_id in ids:
            rows.append(span(
                **common, period="2006-2010", station=f"cumulative {low:g}-{high:g} cm cluster",
                low=low / 5, high=high / 5, note=f"{low:g}-{high:g} cm over 5 years (p. 23)",
                district_id=district_id, tier=CLUSTER, kind="cluster",
                confidence="named district",
            ))

    rows.append(record(**common, period="1978-2007", station="ม.รามคำแหง เขตบางกะปิ",
                       rate=108 / 30, note="108 cm cumulative over 30 years; historical",
                       district_id="1006", kind="historical", confidence="named district"))
    return rows


def district_reference(studies: pd.DataFrame, districts: gpd.GeoDataFrame) -> pd.DataFrame:
    """Per district, aggregate the strongest tier of evidence available."""
    usable = studies.dropna(subset=["district_id", "evidence_tier", "subsidence_rate_cm_yr"])
    best = usable.groupby("district_id")["evidence_tier"].transform("min")
    usable = usable[usable["evidence_tier"] == best]
    # Rates have been declining, so a newer study replaces an older one.
    end_year = usable["study_period"].str[-4:].astype(int)
    usable = usable[end_year == end_year.groupby(usable["district_id"]).transform("max")]
    # One value per station first, so levelling + InSAR do not count as two stations.
    stations = usable.groupby(["district_id", "station_or_area_name"]).agg(
        rate=("subsidence_rate_cm_yr", "mean"), low=("min_cm_yr", "min"),
        high=("max_cm_yr", "max"), tier=("evidence_tier", "first"),
        period=("study_period", "first"), source=("source_file", "first"),
    ).reset_index()

    def joined(values) -> str:
        return "; ".join(sorted(set(values)))

    reference = stations.groupby("district_id").agg(
        mean_cm_yr=("rate", "mean"), min_cm_yr=("low", "min"), max_cm_yr=("high", "max"),
        station_count=("station_or_area_name", "nunique"), evidence_tier=("tier", "first"),
        study_period=("period", joined), source_files=("source", joined),
        stations=("station_or_area_name", joined),
    ).reset_index()
    prefix = districts.province_id.astype(str).eq("10").map({True: "เขต", False: "อำเภอ"})
    names = dict(zip(districts.district_id.astype(str), prefix + districts.district_name_th))
    reference.insert(1, "display_name", reference.district_id.map(names))
    return reference.round({"mean_cm_yr": 4, "min_cm_yr": 4, "max_cm_yr": 4})


def main() -> None:
    districts = gpd.read_file(DISTRICTS_PATH)
    districts["district_id"] = districts["district_id"].astype(str)
    districts_m = districts.to_crs(32647)

    studies = pd.DataFrame(
        ncce19_rows(districts_m) + gte44_rows() + sgi14_rows() + dgr_rows()
    )
    prefix = districts.province_id.astype(str).eq("10").map({True: "เขต", False: "อำเภอ"})
    names = dict(zip(districts.district_id, prefix + districts.district_name_th))
    studies["display_name"] = studies["district_id"].map(names)

    INTERIM_DIR.mkdir(parents=True, exist_ok=True)
    studies.to_csv(INTERIM_DIR / "extracted_subsidence_studies.csv",
                   index=False, encoding="utf-8-sig")
    reference = district_reference(studies, districts)
    reference.to_csv(INTERIM_DIR / "district_subsidence_reference.csv",
                     index=False, encoding="utf-8-sig")
    print(f"{len(studies)} measurements, {len(reference)} districts with direct evidence")
    print("districts per evidence tier:", reference.evidence_tier.value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()
