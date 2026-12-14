"""Fetch the PM2.5 and factory inputs of build_historical_data.py from public APIs.

PM2.5      Annual station means from the Pollution Control Department (PCD) dataset on
           data.go.th (no key). Station coordinates from Air4Thai. If OPENAQ_API_KEY is
           set, OpenAQ v3 reference monitors fill the station-years PCD does not publish.
Factories  Department of Industrial Works (DIW) class 2 and class 3 registries on
           data.go.th.

Limits of the factory data (read before using industrial_risk_score):
  * The registry has no coordinates. Each factory is placed at one point inside its
    district, so district counts are meaningful but point locations are not.
  * It lists only factories that exist today, so end_year is always empty and closed
    factories are missing from earlier years.
  * Factories inside industrial estates are not included.

No value is ever invented. If a source is down or incomplete, drop a file in place and
rerun:
  data/raw/pm25/pm25_manual.csv          lon,lat,year,pm25_ugm3 (merged with fetched rows)
  data/raw/factories/manual/*.csv|xlsx   DIW registry files (used instead of the API)

Exit code: 0 complete, 1 a source failed, 2 written but some PM2.5 years are missing.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from pyproj import Transformer
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parents[1]
DISTRICTS_PATH = ROOT / "data" / "processed" / "districts.geojson"
PM25_PATH = ROOT / "data" / "raw" / "pm25" / "pm25_stations.csv"
FACTORY_PATH = ROOT / "data" / "raw" / "factories" / "factories.csv"

CKAN = "https://data.go.th/api/3/action"
PCD_DATASET = "12_15_pm2-5_as_1y"
AIR4THAI_URL = "https://air4thai.com/services/getNewAQI_JSON.php"
OPENAQ = "https://api.openaq.org/v3"
TIMEOUT = (20, 180)

YEARS = range(2016, 2026)
PM25_RANGE = (5.0, 100.0)  # plausible annual mean, ug/m3; rejects shifted PCD columns
MIN_DAYS = 180             # valid days needed for a PCD annual mean
MIN_COVERAGE_PCT = 50      # same rule for OpenAQ
DUPLICATE_DEG = 0.005      # about 500 m: same station in two sources

PROVINCES = {
    "10": "กรุงเทพมหานคร", "11": "สมุทรปราการ", "12": "นนทบุรี",
    "13": "ปทุมธานี", "73": "นครปฐม", "74": "สมุทรสาคร",
}

# PCD station label (whitespace removed) -> Air4Thai station ID.
STATION_IDS = {
    "มหาวิทยาลัยราชภัฏบ้านสมเด็จเจ้าพระยาเขตธนบุรี": "02t",
    "แขวงบางนาเขตบางนา": "05t",
    "แขวงคลองจั่นเขตบางกะปิ": "o10",
    "แขวงช่องนนทรีเขตยานนาวา": "12t",
    "แขวงพญาไทเขตพญาไท": "59t",
    "แขวงพลับพลาเขตวังทองหลาง": "61t",
    "ริมถนนพระราม4เขตปทุมวัน": "50t",
    "ริมถนนอินทรพิทักษ์เขตธนบุรี": "52t",
    "ริมถนนลาดพร้าวเขตวังทองหลาง": "53t",
    "ริมถนนดินแดงเขตดินแดง": "54t",
    "ริมถนนดินแดงเขตดิแดง": "54t",
    "ต.บางโปรงอ.เมือง": "16t",
    "ต.ตลาดอ.พระประแดง": "17t",
    "ต.ปากน้ำอ.เมือง": "18t",
    "ต.บางเสาธงอ.บางเสาธง": "19t",
    "ต.คลองหนึ่งอ.คลองหลวง": "20t",
    "อ.บางพูดอ.ปากเกร็ด": "22t",
    "ต.อ้อมน้อยอ.กระทุ่มแบน": "14t",
    "ต.มหาชัยอ.เมือง": "27t",
    "ต.นครปฐมอ.เมือง": "o69",
}

log = logging.getLogger("fetch")


class SourceError(RuntimeError):
    """A public source is unreachable or no longer has the expected shape."""


def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=4, backoff_factor=3, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = "bkk-etl/1.0"
    return session


SESSION = make_session()


def get(url: str, **kwargs) -> requests.Response:
    try:
        response = SESSION.get(url, timeout=TIMEOUT, **kwargs)
        response.raise_for_status()
    except requests.RequestException as error:
        raise SourceError(f"{url}: {error}") from error
    return response


def get_json(url: str, **kwargs) -> dict:
    try:
        return get(url, **kwargs).json()
    except ValueError as error:
        raise SourceError(f"{url} did not return JSON") from error


def ckan(action: str, **params):
    payload = get_json(f"{CKAN}/{action}", params=params)
    if not payload.get("success"):
        raise SourceError(f"CKAN {action} failed: {payload.get('error')}")
    return payload["result"]


def read_table(content: bytes, name: str) -> pd.DataFrame:
    if name.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(content), dtype=str)
    for encoding in ("utf-8-sig", "cp874"):
        try:
            return pd.read_csv(io.BytesIO(content), dtype=str, encoding=encoding)
        except UnicodeDecodeError:
            continue
        except pd.errors.ParserError as error:
            raise SourceError(f"{name} is not a readable CSV: {error}") from error
    raise SourceError(f"{name}: unknown text encoding")


def squash(value) -> str:
    return re.sub(r"\s+", "", str(value)).replace("ํา", "ำ")


class Districts:
    """District lookup and bounding box from data/processed/districts.geojson."""

    def __init__(self, path: Path):
        if not path.exists():
            raise SourceError(f"{path} not found. Run etl/build_historical_data.py first.")
        frame = gpd.read_file(path).to_crs("EPSG:4326")
        missing = {"district_id", "district_name_th"} - set(frame.columns)
        if missing:
            raise SourceError(f"{path} lacks properties {sorted(missing)}")
        self.bounds = frame.total_bounds
        self.points = {}
        for row in frame.itertuples():
            province = str(row.district_id)[:2]
            point = row.geometry.representative_point()
            self.points[(province, self.key(row.district_name_th, province))] = (point.x, point.y)

    @staticmethod
    def key(name, province: str) -> str:
        key = re.sub(r"^(กิ่งอำเภอ|อำเภอ|เขต|อ\.)", "", squash(name))
        return "เมือง" if key.startswith("เมือง") else key

    @staticmethod
    def province_code(name) -> str | None:
        text = squash(name).removeprefix("จังหวัด").removeprefix("จ.")
        if text in ("กรุงเทพ", "กรุงเทพฯ", "กทม."):
            return "10"
        return next((code for code, th in PROVINCES.items() if th == text), None)

    def point(self, province: str | None, district) -> tuple[float, float] | None:
        return self.points.get((province, self.key(district, province or "")))

    def inside(self, frame: pd.DataFrame) -> pd.Series:
        minx, miny, maxx, maxy = self.bounds
        return frame["lon"].between(minx, maxx) & frame["lat"].between(miny, maxy)


# --------------------------------------------------------------------------- PM2.5
def air4thai_coords() -> dict[str, tuple[float, float]]:
    try:
        try:
            # No retry adapter here: a certificate error would be retried pointlessly.
            payload = requests.get(AIR4THAI_URL, timeout=TIMEOUT).json()
        except requests.exceptions.SSLError:
            # The server omits an intermediate certificate. The system curl on Windows
            # and macOS can complete the chain; verification stays on.
            curl = shutil.which("curl")
            if not curl:
                raise
            out = subprocess.run(
                [curl, "-sSfL", "--max-time", "180", AIR4THAI_URL],
                capture_output=True, check=True,
            ).stdout
            payload = requests.models.complexjson.loads(out.decode("utf-8-sig"))
        return {
            s["stationID"]: (float(s["long"]), float(s["lat"])) for s in payload["stations"]
        }
    except (requests.RequestException, subprocess.CalledProcessError, ValueError,
            KeyError, TypeError) as error:
        log.warning("Air4Thai unavailable (%s); PCD stations use district points", error)
        return {}


def station_point(label: str, province_name: str, coords: dict, districts: Districts):
    """Return (lon, lat, exact). Falls back to the district named in the station label."""
    station_id = STATION_IDS.get(squash(label))
    if station_id in coords:
        return (*coords[station_id], True)
    match = re.search(r"(?:เขต|อ\.)\s*([^\s/,()]+)\s*$", str(label).strip())
    if not match:
        return None
    name = match.group(1)
    if province_name.startswith("กรุงเทพ"):
        candidates = ["10", "11"]
    else:
        candidates = [districts.province_code(province_name)]
    for province in candidates:
        point = districts.point(province, name)
        if point:
            return (*point, False)
    return None


def fetch_pcd(districts: Districts) -> pd.DataFrame:
    resources = ckan("package_show", id=PCD_DATASET)["resources"]
    coords = air4thai_coords()
    wanted = ("กรุงเทพ", *list(PROVINCES.values())[1:])
    rows, unplaced, approximate, implausible = [], set(), set(), 0
    for resource in resources:
        url = resource.get("url", "")
        year_match = re.search(r"_(20\d{2})_", url.rsplit("/", 1)[-1])
        if not year_match or int(year_match.group(1)) not in YEARS:
            continue
        year = int(year_match.group(1))
        try:
            table = read_table(get(url).content, url)
        except SourceError as error:
            log.warning("skipped PCD file: %s", error)
            continue
        annual = next((c for c in table.columns if "1y" in c.lower()), None)
        days = next((c for c in table.columns if "exceed" in c.lower()), None)
        if annual is None or not {"Station", "Province"} <= set(table.columns):
            log.warning("PCD schema changed, skipped %s: %s", url, list(table.columns))
            continue
        for _, row in table.iterrows():
            province = str(row["Province"]).strip()
            value = pd.to_numeric(row[annual], errors="coerce")
            if not province.startswith(wanted) or pd.isna(value):
                continue
            if not PM25_RANGE[0] <= value <= PM25_RANGE[1]:
                implausible += 1
                continue
            counted = re.search(r"/\s*(\d+)", str(row[days])) if days else None
            if counted and int(counted.group(1)) < MIN_DAYS:
                continue
            label = str(row["Station"]).strip()
            point = station_point(label, province, coords, districts)
            if point is None:
                unplaced.add(label)
                continue
            lon, lat, exact = point
            if not exact:
                approximate.add(label)
            rows.append((lon, lat, year, float(value)))
    if implausible:
        log.warning("PCD: dropped %d implausible annual values", implausible)
    if approximate:
        log.warning("PCD: placed at district point: %s", "; ".join(sorted(approximate)))
    if unplaced:
        log.warning("PCD: no coordinates, dropped: %s", "; ".join(sorted(unplaced)))
    if not rows:
        raise SourceError("PCD dataset returned no usable rows")
    return pd.DataFrame(rows, columns=["lon", "lat", "year", "pm25_ugm3"])


def openaq_get(path: str, key: str, **params) -> list:
    response = get(f"{OPENAQ}{path}", params=params, headers={"X-API-Key": key})
    # Free keys allow 60 requests a minute.
    time.sleep(1.1)
    try:
        return response.json()["results"]
    except (ValueError, KeyError) as error:
        raise SourceError(f"OpenAQ {path}: unexpected response") from error


def fetch_openaq(key: str, districts: Districts) -> pd.DataFrame:
    rows, page = [], 1
    bbox = ",".join(f"{v:.4f}" for v in districts.bounds)
    while True:
        locations = openaq_get(
            "/locations", key, bbox=bbox, parameters_id=2, monitor="true",
            limit=1000, page=page)
        for location in locations:
            try:
                lon = location["coordinates"]["longitude"]
                lat = location["coordinates"]["latitude"]
                sensors = [s["id"] for s in location["sensors"] if s["parameter"]["id"] == 2]
                for sensor in sensors:
                    for item in openaq_get(f"/sensors/{sensor}/years", key, limit=100):
                        year = int(item["period"]["datetimeFrom"]["local"][:4])
                        value = item["value"]
                        covered = (item.get("coverage") or {}).get("percentComplete") or 0
                        if (year in YEARS and value is not None and covered >= MIN_COVERAGE_PCT
                                and PM25_RANGE[0] <= value <= PM25_RANGE[1]):
                            rows.append((lon, lat, year, float(value)))
            except (KeyError, TypeError) as error:
                raise SourceError(f"OpenAQ schema changed: {error!r}") from error
        if len(locations) < 1000:
            break
        page += 1
    log.info("OpenAQ: %d station-years", len(rows))
    return pd.DataFrame(rows, columns=["lon", "lat", "year", "pm25_ugm3"])


def add_missing(base: pd.DataFrame, extra: pd.DataFrame) -> pd.DataFrame:
    """Append rows of `extra` that have no nearby station in `base` for the same year."""
    keep = []
    for row in extra.itertuples():
        same = base[base["year"] == row.year]
        near = (np.hypot(same["lon"] - row.lon, same["lat"] - row.lat) < DUPLICATE_DEG).any()
        keep.append(not near)
    return pd.concat([base, extra[np.array(keep, dtype=bool)]], ignore_index=True)


def build_pm25(districts: Districts) -> list[int]:
    columns = ["lon", "lat", "year", "pm25_ugm3"]
    result = pd.DataFrame(columns=columns, dtype=float)

    manual = PM25_PATH.with_name("pm25_manual.csv")
    if manual.exists():
        frame = pd.read_csv(manual)
        if not set(columns) <= set(frame.columns):
            raise SourceError(f"{manual} must have columns {columns}")
        result = frame[columns].dropna().astype(float)

    try:
        result = add_missing(result, fetch_pcd(districts))
    except SourceError as error:
        log.error("PCD source failed: %s", error)

    key = os.environ.get("OPENAQ_API_KEY")
    if key:
        try:
            result = add_missing(result, fetch_openaq(key, districts))
        except SourceError as error:
            log.error("OpenAQ source failed: %s", error)
    else:
        log.warning("OPENAQ_API_KEY not set; OpenAQ skipped")

    result = result[districts.inside(result) & result["year"].isin(YEARS)]
    if result.empty:
        raise SourceError(f"No PM2.5 data. Provide {manual} and rerun.")
    result = result.astype({"year": int})
    result = result.groupby(["lon", "lat", "year"], as_index=False)["pm25_ugm3"].mean()
    result["pm25_ugm3"] = result["pm25_ugm3"].round(2)
    write_csv(result.sort_values(["year", "lon", "lat"]), PM25_PATH)

    log.info("PM2.5 stations per year: %s", result["year"].value_counts().sort_index().to_dict())
    return [y for y in YEARS if y not in set(result["year"])]


# ----------------------------------------------------------------------- factories
def pick_column(table: pd.DataFrame, *names: str) -> str | None:
    lookup = {squash(c).lower(): c for c in table.columns}
    return next((lookup[n] for n in names if n in lookup), None)


def registry_table(table: pd.DataFrame, source: str) -> pd.DataFrame:
    needed = {"ปีที่อนุญาต", "อำเภอ", "จังหวัด"}
    table.columns = [str(c).strip() for c in table.columns]
    if not needed <= set(table.columns):
        raise SourceError(f"{source} lacks columns {sorted(needed - set(table.columns))}")
    return table


def download_registry(factory_class: int) -> pd.DataFrame:
    """Newest nationwide DIW dataset for one factory class that has the expected columns."""
    title = f"ข้อมูลโรงงานจำพวกที่{factory_class}"
    found = ckan("package_search", q="ข้อมูลโรงงาน", fq="organization:diw", rows=500)
    packages = [p for p in found["results"] if squash(p.get("title", "")) == title]
    packages.sort(key=lambda p: p.get("metadata_modified", ""), reverse=True)
    for package in packages:
        for resource in package.get("resources", []):
            if resource.get("format", "").upper() not in ("CSV", "XLSX"):
                continue
            url = resource["url"]
            try:
                log.info("downloading class %d registry: %s", factory_class, url)
                return registry_table(read_table(get(url).content, url), url)
            except SourceError as error:
                log.warning("%s; trying the next resource", error)
    raise SourceError(f"No usable DIW class {factory_class} dataset on data.go.th")


def load_registry() -> pd.DataFrame:
    folder = FACTORY_PATH.parent / "manual"
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in (".csv", ".xlsx"))
    if files:
        log.info("using %d manual registry file(s) in %s", len(files), folder)
        tables = [registry_table(read_table(p.read_bytes(), p.name), p.name) for p in files]
    else:
        tables = [download_registry(c) for c in (2, 3)]
    return pd.concat(tables, ignore_index=True)


def coordinates_from_columns(table: pd.DataFrame) -> pd.DataFrame:
    """lon/lat from the registry itself, if a future release publishes them."""
    lon = pick_column(table, "lon", "lng", "long", "longitude", "ลองจิจูด")
    lat = pick_column(table, "lat", "latitude", "ละติจูด")
    east = pick_column(table, "utm_e", "easting", "utme", "พิกัดx")
    north = pick_column(table, "utm_n", "northing", "utmn", "พิกัดy")
    out = pd.DataFrame(np.nan, index=table.index, columns=["lon", "lat"])
    if lon and lat:
        out["lon"] = pd.to_numeric(table[lon], errors="coerce")
        out["lat"] = pd.to_numeric(table[lat], errors="coerce")
    if east and north:
        x = pd.to_numeric(table[east], errors="coerce")
        y = pd.to_numeric(table[north], errors="coerce")
        utm = out["lon"].isna() & x.between(100_000, 900_000) & y.between(1_000_000, 2_400_000)
        if utm.any():
            transformer = Transformer.from_crs("EPSG:32647", "EPSG:4326", always_xy=True)
            out.loc[utm, "lon"], out.loc[utm, "lat"] = transformer.transform(
                x[utm].to_numpy(), y[utm].to_numpy())
    return out


def build_factories(districts: Districts) -> None:
    table = load_registry()
    province = table["จังหวัด"].map(districts.province_code, na_action="ignore")
    table = table[province.notna()]
    province = province[province.notna()]
    id_columns = [c for c in ("เลขทะเบียนโรงงานเดิม", "fid", "เลขทะเบียนโรงงานใหม่") if c in table]
    duplicated = table.duplicated()
    table, province = table[~duplicated], province[~duplicated]
    log.info("registry rows in the six provinces: %d (identifier columns: %s)",
             len(table), id_columns)

    year = pd.to_numeric(table["ปีที่อนุญาต"], errors="coerce")
    year = year.where(year < 2400, year - 543)  # Buddhist Era -> CE
    year = year.where(year.between(1900, max(YEARS) + 2))

    coords = coordinates_from_columns(table)
    coords = coords.where(districts.inside(coords), np.nan)
    from_source = int(coords["lon"].notna().sum())
    unmatched = []
    for index in coords.index[coords["lon"].isna()]:
        point = districts.point(province[index], table.at[index, "อำเภอ"])
        if point:
            coords.loc[index] = point
        else:
            unmatched.append(str(table.at[index, "อำเภอ"]))

    result = coords.assign(start_year=year, end_year=pd.NA)
    result = result[districts.inside(result) & result["start_year"].notna()]
    log.info("factory coordinates from registry: %d, from district: %d",
             from_source, len(coords) - from_source - len(unmatched))
    if year.isna().any():
        log.warning("dropped %d rows without a permit year", int(year.isna().sum()))
    if unmatched:
        log.warning("dropped %d rows with unknown district: %s",
                    len(unmatched), sorted(set(unmatched))[:10])
    if len(result) < 0.9 * len(table) or result.empty:
        raise SourceError(f"Only {len(result)} of {len(table)} rows usable; schema changed?")
    result = result.astype({"start_year": int})
    write_csv(result[["lon", "lat", "start_year", "end_year"]], FACTORY_PATH)


# ---------------------------------------------------------------------------- main
def write_csv(frame: pd.DataFrame, path: Path) -> None:
    """Replace the target only after the whole file is written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    frame.to_csv(temporary, index=False, encoding="utf-8")
    temporary.replace(path)
    log.info("wrote %s (%d rows)", path.relative_to(ROOT), len(frame))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", choices=["pm25", "factories"], help="run one step")
    only = parser.parse_args().only
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    failed, missing_years = False, []
    try:
        districts = Districts(DISTRICTS_PATH)
    except SourceError as error:
        log.error("%s", error)
        return 1
    if only in (None, "pm25"):
        try:
            missing_years = build_pm25(districts)
        except SourceError as error:
            log.error("PM2.5 step failed, existing file kept: %s", error)
            failed = True
    if only in (None, "factories"):
        try:
            build_factories(districts)
        except SourceError as error:
            log.error("factory step failed, existing file kept: %s", error)
            log.error("Fallback: download the DIW class 2 and 3 files into %s",
                      FACTORY_PATH.parent / "manual")
            failed = True
    if missing_years:
        log.error("No PM2.5 data for %s. build_historical_data.py needs every year: set "
                  "OPENAQ_API_KEY or add rows to %s",
                  missing_years, PM25_PATH.with_name("pm25_manual.csv"))
    return 1 if failed else 2 if missing_years else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
