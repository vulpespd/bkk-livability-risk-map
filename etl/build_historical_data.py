"""Build districts.geojson and the historical part of hazard_trends.csv (docs/SCHEMA.md v1.0.0).

USE_MOCK_DATA = True   synthetic metrics on real district boundaries. The boundaries are
                       read from data/raw/boundaries/, or downloaded there on first run.
USE_MOCK_DATA = False  full spatial ETL from these files under data/raw/:

    boundaries/*.geojson|gpkg|shp        district polygons with a DOPA code column
                                         (district_id, amp_code or ADM2_PCODE)
    flood/flood_<year>.geojson|gpkg|shp  inundation polygons, one file per year 2016-2025
    subsidence/subsidence_points.csv     lon, lat, year, rate_cm_yr  (positive = sinking)
    elevation/dem.tif                    baseline DEM, metres above MSL
    lst/lst_<year>.tif                   annual mean daytime LST in deg C, 2016-2025
    factories/factories.csv              lon, lat, start_year, end_year (empty = still active)
    pm25/pm25_stations.csv               lon, lat, year, pm25_ugm3  (annual station means)

Subsidence rates are then calibrated against published studies, from
data/interim/district_subsidence_reference.csv (run etl.extract_subsidence_studies first).

CSV coordinates are EPSG:4326. Vector and raster inputs must declare their CRS.
"""

from __future__ import annotations

import json
from pathlib import Path

USE_MOCK_DATA = False

import geopandas as gpd
import joblib
import numpy as np
import pandas as pd
import requests
import shapely
from rasterio import open as open_raster
from rasterio.enums import Resampling
from rasterio.mask import mask as raster_mask
from rasterio.vrt import WarpedVRT
from shapely.geometry import MultiPolygon, Point, mapping, shape
from sklearn.cluster import KMeans
from sklearn.neighbors import NearestNeighbors

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
PROCESSED_DIR = ROOT / "data" / "processed"
ARTIFACT_DIR = ROOT / "models" / "artifacts"

BOUNDARY_URL = (
    "https://raw.githubusercontent.com/chingchai/OpenGISData-Thailand/master/districts.geojson"
)

CRS_GEO = "EPSG:4326"
CRS_METRIC = "EPSG:32647"
YEARS = list(range(2016, 2026))
DEM_BASELINE_YEAR = 2016
SIMPLIFY_TOLERANCE_DEG = 0.0001
MAX_GEOJSON_BYTES = 15 * 1024 * 1024
SAMPLE_SPACING_M = 500
IDW_NEIGHBORS = 8
RANDOM_SEED = 42
SUBSIDENCE_REFERENCE = ROOT / "data" / "interim" / "district_subsidence_reference.csv"
# Share of the gap between the GNSS interpolation and the literature that is closed.
# These are judgement calls: older and coarser evidence moves a district less.
WEIGHT_RECENT_POINT = 1.0   # measured inside 2016-2025
WEIGHT_OLDER_POINT = 0.5    # benchmarks or zone rates from before 2016
WEIGHT_CLUSTER = 0.25       # 2006-2010 cumulative-subsidence classes
CLUSTER_TIER = 3

PROVINCES = {
    "10": ("กรุงเทพมหานคร", "Bangkok", 50),
    "11": ("สมุทรปราการ", "Samut Prakan", 6),
    "12": ("นนทบุรี", "Nonthaburi", 6),
    "13": ("ปทุมธานี", "Pathum Thani", 7),
    "73": ("นครปฐม", "Nakhon Pathom", 7),
    "74": ("สมุทรสาคร", "Samut Sakhon", 3),
}

_DISTRICT_TABLE = """
1001|พระนคร|Phra Nakhon
1002|ดุสิต|Dusit
1003|หนองจอก|Nong Chok
1004|บางรัก|Bang Rak
1005|บางเขน|Bang Khen
1006|บางกะปิ|Bang Kapi
1007|ปทุมวัน|Pathum Wan
1008|ป้อมปราบศัตรูพ่าย|Pom Prap Sattru Phai
1009|พระโขนง|Phra Khanong
1010|มีนบุรี|Min Buri
1011|ลาดกระบัง|Lat Krabang
1012|ยานนาวา|Yan Nawa
1013|สัมพันธวงศ์|Samphanthawong
1014|พญาไท|Phaya Thai
1015|ธนบุรี|Thon Buri
1016|บางกอกใหญ่|Bangkok Yai
1017|ห้วยขวาง|Huai Khwang
1018|คลองสาน|Khlong San
1019|ตลิ่งชัน|Taling Chan
1020|บางกอกน้อย|Bangkok Noi
1021|บางขุนเทียน|Bang Khun Thian
1022|ภาษีเจริญ|Phasi Charoen
1023|หนองแขม|Nong Khaem
1024|ราษฎร์บูรณะ|Rat Burana
1025|บางพลัด|Bang Phlat
1026|ดินแดง|Din Daeng
1027|บึงกุ่ม|Bueng Kum
1028|สาทร|Sathon
1029|บางซื่อ|Bang Sue
1030|จตุจักร|Chatuchak
1031|บางคอแหลม|Bang Kho Laem
1032|ประเวศ|Prawet
1033|คลองเตย|Khlong Toei
1034|สวนหลวง|Suan Luang
1035|จอมทอง|Chom Thong
1036|ดอนเมือง|Don Mueang
1037|ราชเทวี|Ratchathewi
1038|ลาดพร้าว|Lat Phrao
1039|วัฒนา|Watthana
1040|บางแค|Bang Khae
1041|หลักสี่|Lak Si
1042|สายไหม|Sai Mai
1043|คันนายาว|Khan Na Yao
1044|สะพานสูง|Saphan Sung
1045|วังทองหลาง|Wang Thonglang
1046|คลองสามวา|Khlong Sam Wa
1047|บางนา|Bang Na
1048|ทวีวัฒนา|Thawi Watthana
1049|ทุ่งครุ|Thung Khru
1050|บางบอน|Bang Bon
1101|เมืองสมุทรปราการ|Mueang Samut Prakan
1102|บางบ่อ|Bang Bo
1103|บางพลี|Bang Phli
1104|พระประแดง|Phra Pradaeng
1105|พระสมุทรเจดีย์|Phra Samut Chedi
1106|บางเสาธง|Bang Sao Thong
1201|เมืองนนทบุรี|Mueang Nonthaburi
1202|บางกรวย|Bang Kruai
1203|บางใหญ่|Bang Yai
1204|บางบัวทอง|Bang Bua Thong
1205|ไทรน้อย|Sai Noi
1206|ปากเกร็ด|Pak Kret
1301|เมืองปทุมธานี|Mueang Pathum Thani
1302|คลองหลวง|Khlong Luang
1303|ธัญบุรี|Thanyaburi
1304|หนองเสือ|Nong Suea
1305|ลาดหลุมแก้ว|Lat Lum Kaeo
1306|ลำลูกกา|Lam Luk Ka
1307|สามโคก|Sam Khok
7301|เมืองนครปฐม|Mueang Nakhon Pathom
7302|กำแพงแสน|Kamphaeng Saen
7303|นครชัยศรี|Nakhon Chai Si
7304|ดอนตูม|Don Tum
7305|บางเลน|Bang Len
7306|สามพราน|Sam Phran
7307|พุทธมณฑล|Phutthamonthon
7401|เมืองสมุทรสาคร|Mueang Samut Sakhon
7402|กระทุ่มแบน|Krathum Baen
7403|บ้านแพ้ว|Ban Phaeo
"""
DISTRICTS = {
    code: (name_th, name_en)
    for code, name_th, name_en in (
        line.split("|") for line in _DISTRICT_TABLE.strip().splitlines()
    )
}

GEO_COLUMNS = [
    "district_id", "province_id", "district_name_th", "district_name_en",
    "province_name_th", "province_name_en", "area_sqkm",
]
RAW_METRICS = {  # column: (min, max, decimals)
    "flood_area_pct": (0, 100, 2),
    "subsidence_rate_cm_yr": (-5, 15, 3),
    "mean_elevation_m": (-5, 50, 3),
    "mean_lst_c": (20, 50, 2),
    "factory_count": (0, np.inf, 0),
    "factory_density_sqkm": (0, np.inf, 3),
    "pm25_mean_ugm3": (0, 150, 2),
}
SCALED_METRICS = [c for c in RAW_METRICS if c != "factory_count"]
LOG1P_METRICS = {"factory_density_sqkm"}
FACTOR_SCORES = [
    "flood_risk_score", "subsidence_risk_score", "heat_risk_score",
    "industrial_risk_score", "pm25_risk_score",
]
WEIGHTS = np.full(len(FACTOR_SCORES), 0.20)
CLUSTER_LABELS_TH = {
    0: "ความเสี่ยงต่ำ",
    1: "ความเสี่ยงปานกลาง",
    2: "ความเสี่ยงสูง",
    3: "ความเสี่ยงสูงมาก",
}
CSV_COLUMNS = [
    "district_id", "year", "data_type", *RAW_METRICS, *FACTOR_SCORES,
    "overall_risk_score", "risk_cluster_id", "risk_cluster_th",
]


# ---------------------------------------------------------------------------
# Boundaries
# ---------------------------------------------------------------------------
def find_boundary_file() -> Path | None:
    folder = RAW_DIR / "boundaries"
    for pattern in ("*.geojson", "*.gpkg", "*.shp"):
        matches = sorted(folder.glob(pattern))
        if matches:
            return matches[0]
    return None


def download_boundaries() -> Path:
    target = RAW_DIR / "boundaries" / "districts.geojson"
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading district boundaries from {BOUNDARY_URL}")
    response = requests.get(BOUNDARY_URL, timeout=120)
    response.raise_for_status()
    target.write_bytes(response.content)
    return target


def to_multipolygon(geom) -> MultiPolygon:
    """Keep only the polygonal parts of a geometry, as a MultiPolygon."""
    parts = []
    for part in shapely.get_parts(geom):
        if part.geom_type == "Polygon":
            parts.append(part)
        elif part.geom_type in ("MultiPolygon", "GeometryCollection"):
            parts.extend(to_multipolygon(part).geoms)
    return MultiPolygon([p for p in parts if not p.is_empty and p.area > 0])


def round_coords(value):
    if isinstance(value, (list, tuple)):
        return [round_coords(v) for v in value]
    return round(float(value), 6)


def load_districts() -> gpd.GeoDataFrame:
    path = find_boundary_file()
    if path is None:
        if not USE_MOCK_DATA:
            raise FileNotFoundError(f"No district boundary file in {RAW_DIR / 'boundaries'}")
        path = download_boundaries()
    source = gpd.read_file(path)
    if source.crs is None:
        raise ValueError(f"{path} has no CRS")

    lookup = {c.lower(): c for c in source.columns}
    code_column = next(
        (lookup[c] for c in ("district_id", "amp_code", "adm2_pcode") if c in lookup), None
    )
    if code_column is None:
        raise ValueError(f"{path} needs a district_id, amp_code or ADM2_PCODE column")

    source["district_id"] = (
        source[code_column].astype(str).str.replace(r"^TH", "", regex=True)
        .str.replace(r"\.0$", "", regex=True)
    )
    source = source[source["district_id"].isin(DISTRICTS)][["district_id", "geometry"]]
    missing = sorted(set(DISTRICTS) - set(source["district_id"]))
    if missing:
        raise ValueError(f"Boundary file is missing districts: {missing}")

    source = source.to_crs(CRS_METRIC)
    source["geometry"] = shapely.make_valid(source.geometry.values)
    dissolved = source.dissolve(by="district_id", as_index=False).sort_values("district_id")
    dissolved = dissolved.to_crs(CRS_GEO)

    geometries = []
    for geom in dissolved.geometry:
        geom = geom.simplify(SIMPLIFY_TOLERANCE_DEG, preserve_topology=True)
        geom = shapely.set_precision(shapely.make_valid(geom), 1e-6)
        multi = to_multipolygon(geom)
        geo = mapping(multi)
        geometries.append(shape({"type": geo["type"], "coordinates": round_coords(geo["coordinates"])}))

    gdf = gpd.GeoDataFrame(
        {"district_id": dissolved["district_id"].to_list()}, geometry=geometries, crs=CRS_GEO
    )
    gdf["province_id"] = gdf["district_id"].str[:2]
    gdf["district_name_th"] = gdf["district_id"].map(lambda i: DISTRICTS[i][0])
    gdf["district_name_en"] = gdf["district_id"].map(lambda i: DISTRICTS[i][1])
    gdf["province_name_th"] = gdf["province_id"].map(lambda i: PROVINCES[i][0])
    gdf["province_name_en"] = gdf["province_id"].map(lambda i: PROVINCES[i][1])
    gdf["area_sqkm"] = (gdf.to_crs(CRS_METRIC).area / 1e6).round(3)
    return gdf[GEO_COLUMNS + ["geometry"]].reset_index(drop=True)


def districts_to_geojson(gdf: gpd.GeoDataFrame) -> str:
    features = []
    for row in gdf.itertuples(index=False):
        properties = {column: getattr(row, column) for column in GEO_COLUMNS}
        properties["area_sqkm"] = float(properties["area_sqkm"])
        geo = mapping(row.geometry)
        features.append({
            "type": "Feature",
            "properties": properties,
            "geometry": {"type": geo["type"], "coordinates": round_coords(geo["coordinates"])},
        })
    collection = {"type": "FeatureCollection", "features": features}
    return json.dumps(collection, ensure_ascii=False, separators=(",", ":")) + "\n"


# ---------------------------------------------------------------------------
# Mock data
# ---------------------------------------------------------------------------
def generate_mock_metrics(districts: gpd.GeoDataFrame) -> pd.DataFrame:
    """Synthetic panel built from smooth geographic gradients plus correlated noise."""
    rng = np.random.default_rng(RANDOM_SEED)
    metric = districts.to_crs(CRS_METRIC)
    centers = metric.geometry.centroid
    xy = np.column_stack([centers.x, centers.y]) / 1000.0
    lonlat = centers.to_crs(CRS_GEO)
    lon, lat = lonlat.x.to_numpy(), lonlat.y.to_numpy()
    area = districts["area_sqkm"].to_numpy()
    n = len(districts)

    distance = np.linalg.norm(xy[:, None, :] - xy[None, :, :], axis=2)
    kernel = np.exp(-((distance / 10.0) ** 2))
    kernel /= np.linalg.norm(kernel, axis=1, keepdims=True)

    def smooth_noise() -> np.ndarray:
        return kernel @ rng.standard_normal(n)

    def blob(center_lon: float, center_lat: float, radius_km: float) -> np.ndarray:
        dx = (lon - center_lon) * 108.0
        dy = (lat - center_lat) * 111.0
        return np.exp(-(dx**2 + dy**2) / (2 * radius_km**2))

    urban = blob(100.53, 13.75, 12.0)
    industry = (
        1.00 * blob(100.30, 13.62, 10.0)   # Samut Sakhon / Krathum Baen
        + 0.90 * blob(100.54, 13.65, 7.0)  # Phra Pradaeng
        + 0.75 * blob(100.72, 13.58, 12.0)  # Bang Phli / Bang Bo
        + 0.55 * blob(100.62, 14.07, 10.0)  # Khlong Luang
        + 0.45 * blob(100.24, 13.72, 8.0)  # Sam Phran
    )
    coastal = np.clip((13.75 - lat) / 0.25, 0, 1)

    base_elevation = np.clip(
        1.1 + 3.2 * np.clip((100.40 - lon) / 0.55, 0, 1)
        + 2.0 * np.clip((lat - 13.70) / 0.55, 0, 1)
        - 0.6 * coastal + 0.20 * smooth_noise(),
        0.2, None,
    )
    base_subsidence = np.clip(
        0.7 + 1.9 * blob(100.75, 13.60, 15.0) + 1.5 * blob(100.30, 13.55, 14.0)
        + 0.7 * blob(100.65, 14.05, 14.0) + 0.18 * smooth_noise(),
        0.1, None,
    )
    flood_base = np.clip(
        2.0 + 9.0 * blob(100.80, 13.88, 16.0) + 8.0 * blob(100.20, 14.08, 18.0)
        + 6.0 * blob(100.52, 14.02, 9.0) + 7.0 * coastal - 1.5 * urban + 1.5 * smooth_noise(),
        0.3, None,
    )
    lst_base = 31.8 + 5.0 * urban + 2.2 * np.clip(industry, 0, 1.3) + 0.45 * smooth_noise()
    factory_base = area * np.expm1(
        np.clip(0.25 + 2.0 * industry + 0.35 * urban + 0.25 * smooth_noise(), 0.03, None)
    )
    pm_base = 22.0 + 7.5 * urban + 7.0 * np.clip(industry, 0, 1.3) + 1.2 * smooth_noise()

    flood_year = [0.85, 1.25, 0.90, 0.60, 0.80, 1.30, 1.60, 0.70, 1.05, 1.00]
    lst_year = [0.70, -0.30, -0.15, 0.55, 0.25, -0.40, -0.55, 0.45, 0.85, 0.15]
    pm_year = [1.5, 0.2, 1.8, 3.2, 1.6, 0.0, -1.8, 2.0, 0.4, -0.8]

    frames = []
    cumulative_sinking_m = np.zeros(n)
    factory_growth = np.ones(n)
    for i, year in enumerate(YEARS):
        subsidence = np.clip(base_subsidence * (1 - 0.025 * i) + 0.06 * smooth_noise(), -5, 15)
        if year > DEM_BASELINE_YEAR:
            cumulative_sinking_m += subsidence / 100.0
        if i:
            factory_growth *= 1 + np.clip(0.008 + 0.018 * industry + 0.006 * smooth_noise(), -0.01, 0.05)
        count = np.rint(factory_base * factory_growth).astype(int)
        frames.append(pd.DataFrame({
            "district_id": districts["district_id"],
            "year": year,
            "flood_area_pct": np.clip(flood_base * flood_year[i] * np.exp(0.12 * smooth_noise()), 0, 100),
            "subsidence_rate_cm_yr": subsidence,
            "mean_elevation_m": base_elevation - cumulative_sinking_m,
            "mean_lst_c": lst_base + lst_year[i] + 0.06 * i + 0.20 * smooth_noise(),
            "factory_count": count,
            "factory_density_sqkm": count / area,
            "pm25_mean_ugm3": pm_base + pm_year[i] + 0.6 * smooth_noise(),
        }))
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------------------
# Real ETL
# ---------------------------------------------------------------------------
def require(path: Path) -> Path:
    if not path.exists():
        raise FileNotFoundError(f"Required raw input not found: {path}")
    return path


def read_csv_columns(path: Path, columns: list[str]) -> pd.DataFrame:
    frame = pd.read_csv(require(path))
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise ValueError(f"{path} is missing columns: {missing}")
    return frame[columns]


def to_points(frame: pd.DataFrame) -> gpd.GeoDataFrame:
    if frame[["lon", "lat"]].isna().any().any():
        raise ValueError("Point input has empty lon/lat values")
    geometry = gpd.points_from_xy(frame["lon"], frame["lat"])
    return gpd.GeoDataFrame(frame, geometry=geometry, crs=CRS_GEO).to_crs(CRS_METRIC)


def flood_area_pct(districts_m: gpd.GeoDataFrame, year: int) -> np.ndarray:
    folder = RAW_DIR / "flood"
    candidates = [folder / f"flood_{year}{ext}" for ext in (".geojson", ".gpkg", ".shp")]
    path = next((p for p in candidates if p.exists()), None)
    if path is None:
        raise FileNotFoundError(f"No flood layer for {year}: expected {candidates[0]}")
    layer = gpd.read_file(path)
    if layer.empty:
        return np.zeros(len(districts_m))
    if layer.crs is None:
        raise ValueError(f"{path} has no CRS")
    polygons = shapely.make_valid(layer.to_crs(CRS_METRIC).geometry.dropna().values)
    # Union overlapping flood events so no ground is counted twice.
    parts = gpd.GeoSeries([shapely.union_all(polygons)], crs=CRS_METRIC).explode(index_parts=False)
    index = parts.sindex
    result = []
    for district in districts_m.geometry:
        hits = parts.iloc[index.query(district, predicate="intersects")]
        flooded = hits.intersection(district).area.sum()
        result.append(100.0 * flooded / district.area)
    return np.clip(result, 0, 100)


def sample_district_points(districts_m: gpd.GeoDataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Regular grid of points inside each district, for areal means of point data."""
    coords, owners = [], []
    for i, geom in enumerate(districts_m.geometry):
        minx, miny, maxx, maxy = geom.bounds
        gx, gy = np.meshgrid(
            np.arange(minx + SAMPLE_SPACING_M / 2, maxx, SAMPLE_SPACING_M),
            np.arange(miny + SAMPLE_SPACING_M / 2, maxy, SAMPLE_SPACING_M),
        )
        gx, gy = gx.ravel(), gy.ravel()
        inside = shapely.contains_xy(geom, gx, gy)
        points = np.column_stack([gx[inside], gy[inside]])
        if len(points) == 0:
            fallback: Point = geom.representative_point()
            points = np.array([[fallback.x, fallback.y]])
        coords.append(points)
        owners.append(np.full(len(points), i))
    return np.vstack(coords), np.concatenate(owners)


def idw_district_mean(
    observations: gpd.GeoDataFrame, value: str,
    samples: np.ndarray, owners: np.ndarray, n_districts: int,
) -> np.ndarray:
    """Inverse-distance-squared interpolation, averaged over each district's sample points."""
    obs = observations.dropna(subset=[value]).copy()
    if obs.empty:
        raise ValueError(f"No observations for {value}")
    obs["x"], obs["y"] = obs.geometry.x, obs.geometry.y
    obs = obs.groupby(["x", "y"], as_index=False)[value].mean()
    neighbors = NearestNeighbors(n_neighbors=min(IDW_NEIGHBORS, len(obs))).fit(obs[["x", "y"]].to_numpy())
    distance, index = neighbors.kneighbors(samples)
    weights = 1.0 / np.maximum(distance, 1.0) ** 2
    estimate = (weights * obs[value].to_numpy()[index]).sum(axis=1) / weights.sum(axis=1)
    return np.bincount(owners, estimate, n_districts) / np.bincount(owners, minlength=n_districts)


def zonal_mean(path: Path, districts_m: gpd.GeoDataFrame) -> np.ndarray:
    """Mean raster value per district, with the raster warped to EPSG:32647."""
    means = []
    with open_raster(require(path)) as source:
        if source.crs is None:
            raise ValueError(f"{path} has no CRS")
        with WarpedVRT(
            source, crs=CRS_METRIC, resampling=Resampling.bilinear,
            src_nodata=source.nodata, nodata=-9999.0, dtype="float32",
        ) as warped:
            for district_id, geom in zip(districts_m["district_id"], districts_m.geometry):
                values = np.array([])
                for all_touched in (False, True):  # second pass catches coarse pixels
                    try:
                        data, _ = raster_mask(
                            warped, [geom], crop=True, filled=False, indexes=1,
                            all_touched=all_touched,
                        )
                    except ValueError as error:
                        raise ValueError(f"{path} does not cover district {district_id}") from error
                    values = data.compressed()
                    values = values[np.isfinite(values) & (values != -9999.0)]
                    if values.size:
                        break
                if not values.size:
                    raise ValueError(f"{path} has no valid pixels in district {district_id}")
                means.append(float(values.mean()))
    return np.array(means)


def subsidence_calibration(district_ids: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Literature rate and blend weight per district; weight 0 where there is no study."""
    reference = pd.read_csv(require(SUBSIDENCE_REFERENCE), dtype={"district_id": str},
                            encoding="utf-8-sig").set_index("district_id")
    unknown = sorted(set(reference.index) - set(district_ids))
    if unknown:
        raise ValueError(f"{SUBSIDENCE_REFERENCE} has unknown district_id: {unknown}")
    recent = reference["study_period"].str[-4:].astype(int) >= YEARS[0]
    weight = pd.Series(np.where(recent, WEIGHT_RECENT_POINT, WEIGHT_OLDER_POINT), reference.index)
    weight[reference["evidence_tier"] == CLUSTER_TIER] = WEIGHT_CLUSTER
    return (
        reference["mean_cm_yr"].reindex(district_ids, fill_value=0.0).to_numpy(),
        weight.reindex(district_ids, fill_value=0.0).to_numpy(),
    )


def build_real_metrics(districts: gpd.GeoDataFrame) -> pd.DataFrame:
    districts_m = districts.to_crs(CRS_METRIC)
    n = len(districts_m)
    area = districts["area_sqkm"].to_numpy()
    samples, owners = sample_district_points(districts_m)

    subsidence_obs = to_points(read_csv_columns(
        RAW_DIR / "subsidence" / "subsidence_points.csv", ["lon", "lat", "year", "rate_cm_yr"]))
    pm25_obs = to_points(read_csv_columns(
        RAW_DIR / "pm25" / "pm25_stations.csv", ["lon", "lat", "year", "pm25_ugm3"]))
    factories = to_points(read_csv_columns(
        RAW_DIR / "factories" / "factories.csv", ["lon", "lat", "start_year", "end_year"]))
    if factories["start_year"].isna().any():
        raise ValueError("factories.csv has empty start_year values")
    joined = gpd.sjoin(factories, districts_m[["district_id", "geometry"]], predicate="intersects")
    # A point on a shared border is counted in one district only.
    joined = joined[~joined.index.duplicated()]

    baseline_elevation = zonal_mean(RAW_DIR / "elevation" / "dem.tif", districts_m)

    literature, weight = subsidence_calibration(districts_m["district_id"])

    frames = []
    cumulative_sinking_m = np.zeros(n)
    for year in YEARS:
        print(f"  processing {year}")
        subsidence = idw_district_mean(
            subsidence_obs[subsidence_obs["year"] == year], "rate_cm_yr", samples, owners, n)
        subsidence = subsidence + weight * (literature - subsidence)
        if year > DEM_BASELINE_YEAR:
            cumulative_sinking_m += subsidence / 100.0
        active = joined[
            (joined["start_year"] <= year)
            & (joined["end_year"].isna() | (joined["end_year"] > year))
        ]
        count = (
            active.groupby("district_id").size()
            .reindex(districts_m["district_id"], fill_value=0).to_numpy()
        )
        frames.append(pd.DataFrame({
            "district_id": districts["district_id"],
            "year": year,
            "flood_area_pct": flood_area_pct(districts_m, year),
            "subsidence_rate_cm_yr": subsidence,
            "mean_elevation_m": baseline_elevation - cumulative_sinking_m,
            "mean_lst_c": zonal_mean(RAW_DIR / "lst" / f"lst_{year}.tif", districts_m),
            "factory_count": count,
            "factory_density_sqkm": count / area,
            "pm25_mean_ugm3": idw_district_mean(
                pm25_obs[pm25_obs["year"] == year], "pm25_ugm3", samples, owners, n),
        }))
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------------------
# Scoring and clustering (also imported by the forecast script)
# ---------------------------------------------------------------------------
def transform_metric(values: pd.Series, column: str) -> np.ndarray:
    array = values.to_numpy(dtype=float)
    return np.log1p(array) if column in LOG1P_METRICS else array


def fit_minmax_bounds(historical: pd.DataFrame) -> dict[str, tuple[float, float]]:
    """Bounds per metric. factory_density_sqkm bounds are in log1p space."""
    bounds = {}
    for column in SCALED_METRICS:
        values = transform_metric(historical[column], column)
        bounds[column] = (float(values.min()), float(values.max()))
    return bounds


def minmax(frame: pd.DataFrame, column: str, bounds: dict) -> np.ndarray:
    low, high = bounds[column]
    if high == low:
        return np.zeros(len(frame))
    return np.clip(100 * (transform_metric(frame[column], column) - low) / (high - low), 0, 100)


def compute_scores(frame: pd.DataFrame, bounds: dict) -> pd.DataFrame:
    out = frame.copy()
    out["flood_risk_score"] = minmax(out, "flood_area_pct", bounds)
    elevation_low, elevation_high = bounds["mean_elevation_m"]
    # A constant metric scores 0, so it must not turn into 100 when inverted.
    elevation_risk = (
        0.0 if elevation_high == elevation_low
        else 100 - minmax(out, "mean_elevation_m", bounds)
    )
    out["subsidence_risk_score"] = (
        0.5 * minmax(out, "subsidence_rate_cm_yr", bounds) + 0.5 * elevation_risk
    )
    out["heat_risk_score"] = minmax(out, "mean_lst_c", bounds)
    out["industrial_risk_score"] = minmax(out, "factory_density_sqkm", bounds)
    out["pm25_risk_score"] = minmax(out, "pm25_mean_ugm3", bounds)
    out[FACTOR_SCORES] = out[FACTOR_SCORES].round(2)
    out["overall_risk_score"] = np.clip(out[FACTOR_SCORES].to_numpy() @ WEIGHTS, 0, 100).round(2)
    return out


def fit_kmeans(historical: pd.DataFrame) -> KMeans:
    """Fit K-Means and renumber its centroids so predict() returns 0 (low) to 3 (very high)."""
    model = KMeans(n_clusters=4, random_state=RANDOM_SEED, n_init=10)
    model.fit(historical[FACTOR_SCORES].to_numpy(dtype=float))
    order = np.argsort(model.cluster_centers_ @ WEIGHTS)
    model.cluster_centers_ = model.cluster_centers_[order].copy(order="C")
    model.labels_ = np.argsort(order).astype(model.labels_.dtype)[model.labels_]
    return model


def assign_clusters(frame: pd.DataFrame, model: KMeans) -> pd.DataFrame:
    out = frame.copy()
    out["risk_cluster_id"] = model.predict(out[FACTOR_SCORES].to_numpy(dtype=float)).astype("int8")
    out["risk_cluster_th"] = out["risk_cluster_id"].map(CLUSTER_LABELS_TH)
    return out


# ---------------------------------------------------------------------------
# Validation (SCHEMA.md section 5)
# ---------------------------------------------------------------------------
def check(condition, message: str) -> None:
    if not condition:
        raise AssertionError(f"Validation failed: {message}")


def validate(trends: pd.DataFrame, geojson_text: str) -> None:
    features = json.loads(geojson_text)["features"]
    geometries = [shape(f["geometry"]) for f in features]
    geo_ids = [f["properties"]["district_id"] for f in features]
    districts = gpd.GeoDataFrame(
        [f["properties"] for f in features], geometry=geometries, crs=CRS_GEO)

    # Geometry file
    check(len(features) == 79, f"expected 79 features, got {len(features)}")
    check(len(set(geo_ids)) == 79 and set(geo_ids) == set(DISTRICTS), "district_id set is wrong")
    check(all(list(f["properties"]) == GEO_COLUMNS for f in features), "property order is wrong")
    check(not districts[GEO_COLUMNS].isna().any().any(), "null property in districts.geojson")
    check(all(g.geom_type == "MultiPolygon" for g in geometries), "non-MultiPolygon geometry")
    check(all(g.is_valid and not g.is_empty for g in geometries), "invalid or empty geometry")
    check(districts.crs.to_epsg() == 4326, "CRS is not EPSG:4326")
    minx, miny, maxx, maxy = districts.total_bounds
    check(97 < minx < maxx < 106 and 5 < miny < maxy < 21, "coordinates are not lon/lat in Thailand")
    check((districts["province_id"] == districts["district_id"].str[:2]).all(), "province_id mismatch")
    check(
        districts["province_id"].value_counts().to_dict()
        == {k: v[2] for k, v in PROVINCES.items()},
        "district count per province is wrong",
    )
    check((districts["area_sqkm"] > 0).all(), "area_sqkm must be positive")
    check(len(geojson_text.encode("utf-8")) < MAX_GEOJSON_BYTES, "districts.geojson is 15 MB or more")

    # Trend table
    check(list(trends.columns) == CSV_COLUMNS and len(CSV_COLUMNS) == 18, "column names or order")
    check(len(trends) == 790, f"expected 790 rows, got {len(trends)}")
    check(not trends.isna().any().any(), "null values in hazard_trends")
    check(not trends.duplicated(["district_id", "year"]).any(), "duplicate (district_id, year)")
    check(set(trends["district_id"]) == set(geo_ids), "district_id mismatch between files")
    years_per_district = trends.groupby("district_id")["year"].agg(set)
    check(all(y == set(YEARS) for y in years_per_district), "a district is missing years")
    check((trends["data_type"] == "historical").all(), "data_type must be historical")
    for column, (low, high, _) in RAW_METRICS.items():
        check(
            np.isfinite(trends[column]).all() and trends[column].between(low, high).all(),
            f"{column} outside [{low}, {high}]",
        )
    for column in FACTOR_SCORES + ["overall_risk_score"]:
        check(trends[column].between(0, 100).all(), f"{column} outside [0, 100]")
    check(set(trends["risk_cluster_id"]) == {0, 1, 2, 3}, "all four clusters must be present")
    check(
        (trends["risk_cluster_th"] == trends["risk_cluster_id"].map(CLUSTER_LABELS_TH)).all(),
        "risk_cluster_th does not match risk_cluster_id",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    print(f"Mode: {'MOCK (synthetic metrics)' if USE_MOCK_DATA else 'REAL (data/raw)'}")
    districts = load_districts()
    metrics = generate_mock_metrics(districts) if USE_MOCK_DATA else build_real_metrics(districts)

    for column, (_, _, decimals) in RAW_METRICS.items():
        metrics[column] = metrics[column].round(decimals)
    metrics["factory_count"] = metrics["factory_count"].astype("int32")
    metrics["year"] = metrics["year"].astype("int16")
    metrics["data_type"] = "historical"

    bounds = fit_minmax_bounds(metrics)
    scored = compute_scores(metrics, bounds)
    model = fit_kmeans(scored)
    trends = (
        assign_clusters(scored, model)[CSV_COLUMNS]
        .sort_values(["district_id", "year"]).reset_index(drop=True)
    )
    geojson_text = districts_to_geojson(districts)
    validate(trends, geojson_text)

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    geojson_path = PROCESSED_DIR / "districts.geojson"
    csv_path = PROCESSED_DIR / "hazard_trends.csv"
    geojson_path.write_text(geojson_text, encoding="utf-8", newline="\n")
    trends.to_csv(csv_path, index=False, encoding="utf-8", lineterminator="\n")
    joblib.dump(bounds, ARTIFACT_DIR / "minmax_bounds.joblib")
    joblib.dump(model, ARTIFACT_DIR / "kmeans_risk.joblib")

    print("All validation checks passed.")
    print(f"  {geojson_path}  ({geojson_path.stat().st_size / 1e6:.2f} MB, {len(districts)} districts)")
    print(f"  {csv_path}  ({len(trends)} rows, {trends.shape[1]} columns)")
    print(f"  {ARTIFACT_DIR / 'minmax_bounds.joblib'}")
    print(f"  {ARTIFACT_DIR / 'kmeans_risk.joblib'}")
    print("  rows per cluster:", trends["risk_cluster_id"].value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()
