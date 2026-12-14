"""Fetch satellite inputs for build_historical_data.py from Google Earth Engine.

Writes under data/raw/:
    elevation/dem.tif          Copernicus GLO-30, metres, 100 m, EPSG:4326
    lst/lst_<year>.tif         MODIS MOD11A2 annual mean daytime LST, deg C, 250 m
    flood/flood_<year>.geojson Sentinel-1 wet-season inundation polygons
    gee_district_preview.csv   per district and year zonal statistics for inspection

Method notes:
    * GLO-30 is a surface model: buildings and tree canopy raise the values.
    * Flood = 10th percentile of Jul-Nov VV minus median Jan-Apr VV < -3 dB and
      10th percentile < -16 dB, compared within one relative orbit so the incidence
      angle matches, then merged across orbits. Flooded paddy fields are included.
      Dense urban flooding is largely invisible to this radar method.

The other inputs of build_historical_data.py (subsidence, factories, PM2.5) are not
satellite products fetched here.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import ee
import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from rasterio import open as open_raster
from rasterio.transform import from_origin
from shapely.geometry import box, mapping

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
DISTRICTS_PATH = ROOT / "data" / "processed" / "districts.geojson"
PREVIEW_PATH = RAW_DIR / "gee_district_preview.csv"

CRS_GEO = "EPSG:4326"
CRS_METRIC = "EPSG:32647"
FIRST_YEAR, LAST_YEAR = 2016, 2025
EXPECTED_DISTRICTS = 79
BUFFER_M = 1000
NODATA = -9999.0
METERS_PER_DEGREE = 111_319.49
TILE_SIZE = 512
DEM_SCALE_M = 100
LST_SCALE_M = 250
FLOOD_SCALE_M = 100

WET_MONTHS = ("07-01", "12-01")  # July to November, end exclusive
DRY_MONTHS = ("01-01", "05-01")  # January to April, end exclusive
MIN_SCENES_PER_SEASON = 3
CHANGE_DB = -3.0
WATER_DB = -16.0
PERMANENT_WATER_OCCURRENCE = 80
MAX_SLOPE_DEG = 5
MIN_POLYGON_PIXELS = 3
MIN_OBSERVED_FRACTION = 0.95


# ---------------------------------------------------------------------------
# Study area
# ---------------------------------------------------------------------------
def load_districts() -> gpd.GeoDataFrame:
    if not DISTRICTS_PATH.exists():
        raise FileNotFoundError(f"Missing {DISTRICTS_PATH}")
    districts = gpd.read_file(DISTRICTS_PATH)
    if districts.crs is None or districts.crs.to_epsg() != 4326:
        raise ValueError(f"{DISTRICTS_PATH} must be EPSG:4326")
    districts["district_id"] = districts["district_id"].astype(str)
    if len(districts) != EXPECTED_DISTRICTS or districts["district_id"].nunique() != EXPECTED_DISTRICTS:
        raise ValueError(f"Expected {EXPECTED_DISTRICTS} unique districts, got {len(districts)}")
    return districts.sort_values("district_id").reset_index(drop=True)


def study_region(districts: gpd.GeoDataFrame):
    """District union buffered by 1 km, as a shapely geometry in EPSG:4326."""
    union = shapely.union_all(districts.to_crs(CRS_METRIC).geometry.values)
    buffered = union.buffer(BUFFER_M).simplify(50)
    return gpd.GeoSeries([buffered], crs=CRS_METRIC).to_crs(CRS_GEO).iloc[0]


def to_ee_geometry(geom) -> ee.Geometry:
    geo = mapping(geom)
    return ee.Geometry(geo, proj=CRS_GEO, geodesic=False)


def district_collection(districts: gpd.GeoDataFrame) -> ee.FeatureCollection:
    return ee.FeatureCollection([
        ee.Feature(to_ee_geometry(row.geometry), {
            "district_id": row.district_id,
            "district_name_th": row.district_name_th,
        })
        for row in districts.itertuples()
    ])


def grid_for(bounds: tuple[float, float, float, float], scale_m: float) -> dict:
    """North-up EPSG:4326 pixel grid covering bounds."""
    step = scale_m / METERS_PER_DEGREE
    west = math.floor(bounds[0] / step) * step
    south = math.floor(bounds[1] / step) * step
    east = math.ceil(bounds[2] / step) * step
    north = math.ceil(bounds[3] / step) * step
    return {
        "step": step, "west": west, "north": north,
        "width": int(round((east - west) / step)),
        "height": int(round((north - south) / step)),
    }


def crs_transform(grid: dict) -> list[float]:
    return [grid["step"], 0, grid["west"], 0, -grid["step"], grid["north"]]


# ---------------------------------------------------------------------------
# Earth Engine images
# ---------------------------------------------------------------------------
def dem_mosaic() -> ee.Image:
    collection = ee.ImageCollection("COPERNICUS/DEM/GLO30").select("DEM")
    projection = collection.first().projection()
    return collection.mosaic().setDefaultProjection(projection)


def dem_image() -> ee.Image:
    # Average the 30 m cells into each 100 m cell instead of sampling one of them.
    return (dem_mosaic()
            .reduceResolution(ee.Reducer.mean(), maxPixels=64)
            .rename("DEM").toFloat())


def lst_image(year: int) -> ee.Image:
    def to_celsius(image: ee.Image) -> ee.Image:
        qc = image.select("QC_Day")
        produced = qc.bitwiseAnd(3).lte(1)                      # mandatory QA: LST produced
        good_data = qc.rightShift(2).bitwiseAnd(3).eq(0)        # data quality: good
        low_error = qc.rightShift(6).bitwiseAnd(3).lte(1)       # LST error <= 2 K
        return (image.select("LST_Day_1km")
                .updateMask(produced.And(good_data).And(low_error))
                .multiply(0.02).subtract(273.15))

    annual = (ee.ImageCollection("MODIS/061/MOD11A2")
              .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
              .map(to_celsius)
              .mean())
    return annual.unmask(annual.focalMean(2000, "circle", "meters")).rename("LST").toFloat()


def s1_collection(region: ee.Geometry, start: str, end: str) -> ee.ImageCollection:
    return (ee.ImageCollection("COPERNICUS/S1_GRD")
            .filterBounds(region)
            .filterDate(start, end)
            .filter(ee.Filter.eq("instrumentMode", "IW"))
            .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
            .select("VV"))


def usable_orbits(region: ee.Geometry, year: int) -> list[int]:
    """Relative orbits with enough scenes in both seasons of the year."""
    counts = []
    for start, end in (DRY_MONTHS, WET_MONTHS):
        histogram = with_retry(
            s1_collection(region, f"{year}-{start}", f"{year}-{end}")
            .aggregate_histogram("relativeOrbitNumber_start").getInfo)
        counts.append({int(float(k)): v for k, v in histogram.items()})
    dry, wet = counts
    orbits = sorted(
        o for o in set(dry) & set(wet)
        if dry[o] >= MIN_SCENES_PER_SEASON and wet[o] >= MIN_SCENES_PER_SEASON)
    if not orbits:
        raise RuntimeError(f"{year}: no Sentinel-1 orbit covers both seasons; refusing to write zeros")
    return orbits


def flood_image(region: ee.Geometry, year: int, orbits: list[int]) -> ee.Image:
    """1 = flooded, 0 = observed and dry, masked = never observed."""
    detections = []
    for orbit in orbits:
        same_orbit = ee.Filter.eq("relativeOrbitNumber_start", orbit)

        def smooth(image: ee.Image) -> ee.Image:
            return image.focalMedian(100, "circle", "meters")

        dry = (s1_collection(region, f"{year}-{DRY_MONTHS[0]}", f"{year}-{DRY_MONTHS[1]}")
               .filter(same_orbit).map(smooth).median())
        wet = (s1_collection(region, f"{year}-{WET_MONTHS[0]}", f"{year}-{WET_MONTHS[1]}")
               .filter(same_orbit).map(smooth)
               .reduce(ee.Reducer.percentile([10])).rename("VV"))
        detections.append(wet.subtract(dry).lt(CHANGE_DB).And(wet.lt(WATER_DB)).rename("flood"))

    flooded = ee.ImageCollection(detections).max()
    water = (ee.Image("JRC/GSW1_4/GlobalSurfaceWater")
             .select("occurrence").unmask(0).gt(PERMANENT_WATER_OCCURRENCE))
    steep = ee.Terrain.slope(dem_mosaic()).gt(MAX_SLOPE_DEG)
    # Permanent water and slopes count as not flooded, so district area stays the denominator.
    return flooded.where(water.Or(steep), 0).rename("flood").toByte()


# ---------------------------------------------------------------------------
# Transfer helpers
# ---------------------------------------------------------------------------
def with_retry(call, attempts: int = 5):
    for attempt in range(attempts):
        try:
            return call()
        except (ee.EEException, ConnectionError, TimeoutError, OSError) as error:
            if attempt == attempts - 1:
                raise
            wait = 2 ** (attempt + 1)
            print(f"    retry in {wait}s: {error}")
            time.sleep(wait)


def download_array(image: ee.Image, grid: dict) -> np.ndarray:
    """Download a single-band image on the grid, tile by tile, with computePixels."""
    result = np.full((grid["height"], grid["width"]), NODATA, dtype="float32")
    image = image.unmask(NODATA, False).toFloat()
    for row in range(0, grid["height"], TILE_SIZE):
        for col in range(0, grid["width"], TILE_SIZE):
            width = min(TILE_SIZE, grid["width"] - col)
            height = min(TILE_SIZE, grid["height"] - row)
            request = {
                "expression": image,
                "fileFormat": "NPY",
                "grid": {
                    "dimensions": {"width": width, "height": height},
                    "affineTransform": {
                        "scaleX": grid["step"], "shearX": 0,
                        "translateX": grid["west"] + col * grid["step"],
                        "shearY": 0, "scaleY": -grid["step"],
                        "translateY": grid["north"] - row * grid["step"],
                    },
                    "crsCode": CRS_GEO,
                },
            }
            payload = with_retry(lambda: ee.data.computePixels(request))
            tile = np.load(io.BytesIO(payload))
            result[row:row + height, col:col + width] = tile[tile.dtype.names[0]]
    return result


def write_tif(path: Path, data: np.ndarray, grid: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".part.tif")
    with open_raster(
        temporary, "w", driver="GTiff", height=grid["height"], width=grid["width"],
        count=1, dtype="float32", crs=CRS_GEO, nodata=NODATA, compress="deflate",
        transform=from_origin(grid["west"], grid["north"], grid["step"], grid["step"]),
    ) as target:
        target.write(data.astype("float32"), 1)
    temporary.replace(path)


def verify_raster(path: Path, districts: gpd.GeoDataFrame) -> None:
    """Run the same zonal_mean() the builder uses, so bad coverage fails here."""
    from build_historical_data import zonal_mean

    means = zonal_mean(path, districts.to_crs(CRS_METRIC))
    print(f"    verified {path.name}: {len(means)} districts, "
          f"district means {means.min():.2f} to {means.max():.2f}")


# ---------------------------------------------------------------------------
# Flood vectors
# ---------------------------------------------------------------------------
def vectorize(flood: ee.Image, geometry: ee.Geometry, grid: dict) -> ee.FeatureCollection:
    return (flood.selfMask().reduceToVectors(
        geometry=geometry, crs=CRS_GEO, crsTransform=crs_transform(grid),
        geometryType="polygon", eightConnected=True, labelProperty="flood",
        reducer=ee.Reducer.countEvery(), maxPixels=1e9, tileScale=4,
    ).filter(ee.Filter.gte("count", MIN_POLYGON_PIXELS)))


def district_flood_features(flood: ee.Image, geom, grid: dict, depth: int = 0) -> list[dict]:
    """Flood polygons inside one district; splits the district if Earth Engine refuses."""
    collection = vectorize(flood, to_ee_geometry(geom), grid)
    try:
        features, token = [], None
        while True:
            params = {"expression": collection}
            if token:
                params["pageToken"] = token
            page = with_retry(lambda: ee.data.computeFeatures(params), attempts=3)
            features.extend(page.get("features", []))
            token = page.get("nextPageToken")
            if not token:
                return features
    except ee.EEException:
        if depth >= 3:
            raise
        minx, miny, maxx, maxy = geom.bounds
        midx, midy = (minx + maxx) / 2, (miny + maxy) / 2
        features = []
        for quadrant in (box(minx, miny, midx, midy), box(midx, miny, maxx, midy),
                         box(minx, midy, midx, maxy), box(midx, midy, maxx, maxy)):
            part = geom.intersection(quadrant)
            polygons = [p for p in shapely.get_parts(part) if p.geom_type == "Polygon" and p.area > 0]
            for polygon in polygons:
                features.extend(district_flood_features(flood, polygon, grid, depth + 1))
        return features


def district_flood_stats(flood: ee.Image, geom, grid: dict) -> tuple[float, float]:
    """(flood % of district area, fraction of the district Sentinel-1 observed)."""
    stack = flood.unmask(0).multiply(100).rename("flood_pct").addBands(
        flood.mask().gt(0).unmask(0).rename("observed"))
    values = with_retry(stack.reduceRegion(
        reducer=ee.Reducer.mean(), geometry=to_ee_geometry(geom),
        crs=CRS_GEO, crsTransform=crs_transform(grid), maxPixels=1e9, tileScale=4,
    ).getInfo)
    return values["flood_pct"], values["observed"]


def fetch_flood_year(
    year: int, districts: gpd.GeoDataFrame, region: ee.Geometry, grid: dict,
    workers: int, path: Path | None,
) -> dict[str, float]:
    """Return flood % per district and, if path is given, write the polygon file."""
    orbits = usable_orbits(region, year)
    print(f"  flood {year}: relative orbits {orbits}")
    flood = flood_image(region, year, orbits)

    def one(row):
        pct, observed = district_flood_stats(flood, row.geometry, grid)
        if observed < MIN_OBSERVED_FRACTION:
            raise RuntimeError(
                f"{year}: Sentinel-1 observed only {observed:.0%} of district {row.district_id}")
        features = district_flood_features(flood, row.geometry, grid) if path else []
        return row.district_id, pct, features

    percentages, collected = {}, []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(one, row) for row in districts.itertuples()]
        for done, job in enumerate(as_completed(jobs), 1):
            district_id, pct, features = job.result()
            percentages[district_id] = pct
            collected.extend({
                "type": "Feature",
                "properties": {"district_id": district_id, "year": year},
                "geometry": feature["geometry"],
            } for feature in features)
            if done % 20 == 0 or done == len(jobs):
                print(f"    {done}/{len(jobs)} districts")

    if path:
        collected.sort(key=lambda f: f["properties"]["district_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        temporary.write_text(
            json.dumps({"type": "FeatureCollection", "features": collected}), encoding="utf-8")
        temporary.replace(path)
        print(f"    wrote {path.name}: {len(collected)} polygons")
    return percentages


# ---------------------------------------------------------------------------
# Preview CSV
# ---------------------------------------------------------------------------
def zonal_by_district(image: ee.Image, zones: ee.FeatureCollection, grid: dict) -> dict[str, float]:
    reduced = image.rename("v").reduceRegions(
        collection=zones, reducer=ee.Reducer.mean().setOutputs(["mean"]),
        crs=CRS_GEO, crsTransform=crs_transform(grid), tileScale=4,
    ).select(["district_id", "mean"], None, False)
    info = with_retry(reduced.getInfo)
    values = {f["properties"]["district_id"]: f["properties"].get("mean") for f in info["features"]}
    missing = sorted(k for k, v in values.items() if v is None)
    if missing or len(values) != EXPECTED_DISTRICTS:
        raise RuntimeError(f"Zonal statistics incomplete; no value for districts {missing}")
    return values


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------
def run_direct(args, districts, region_geom, years: list[int]) -> None:
    region = to_ee_geometry(region_geom)
    zones = district_collection(districts)
    dem_grid = grid_for(region_geom.bounds, DEM_SCALE_M)
    lst_grid = grid_for(region_geom.bounds, LST_SCALE_M)
    flood_grid = grid_for(region_geom.bounds, FLOOD_SCALE_M)

    def fetch_raster(path: Path, image: ee.Image, grid: dict) -> None:
        if path.exists() and not args.overwrite:
            print(f"  skip {path.name} (exists)")
        else:
            print(f"  download {path.name}")
            write_tif(path, download_array(image.clip(region), grid), grid)
        verify_raster(path, districts)

    dem_path = RAW_DIR / "elevation" / "dem.tif"
    fetch_raster(dem_path, dem_image(), dem_grid)
    for year in years:
        fetch_raster(RAW_DIR / "lst" / f"lst_{year}.tif", lst_image(year), lst_grid)

    # Preview rows already on disk are reused, so reruns skip finished years.
    previous = pd.DataFrame()
    if PREVIEW_PATH.exists():
        previous = pd.read_csv(PREVIEW_PATH, dtype={"district_id": str})
    done_years = set() if previous.empty else set(previous["year"])

    elevation = None
    for year in years:
        flood_path = RAW_DIR / "flood" / f"flood_{year}.geojson"
        need_polygons = args.overwrite or not flood_path.exists()
        if not need_polygons and year in done_years:
            print(f"  skip flood {year} (exists)")
            continue
        flood_pct = fetch_flood_year(
            year, districts, region, flood_grid, args.workers,
            flood_path if need_polygons else None)
        elevation = elevation or zonal_by_district(dem_mosaic(), zones, dem_grid)
        lst = zonal_by_district(lst_image(year), zones, lst_grid)
        rows = pd.DataFrame({
            "district_id": districts["district_id"],
            "district_name_th": districts["district_name_th"],
            "year": year,
            "mean_elevation_m": districts["district_id"].map(elevation).round(3),
            "mean_lst_c": districts["district_id"].map(lst).round(2),
            "flood_area_pct": districts["district_id"].map(flood_pct).round(2),
        })
        if not previous.empty:
            previous = previous[previous["year"] != year]
        previous = pd.concat([previous, rows], ignore_index=True).sort_values(["district_id", "year"])
        PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
        previous.to_csv(PREVIEW_PATH, index=False, encoding="utf-8", lineterminator="\n")

    print(f"Done. Preview: {PREVIEW_PATH}")


def run_drive(args, districts, region_geom, years: list[int]) -> None:
    region = to_ee_geometry(region_geom)
    zones = district_collection(districts)
    tasks: list[tuple[str, ee.batch.Task]] = []

    def wanted(relative: str) -> bool:
        if (RAW_DIR / relative).exists() and not args.overwrite:
            print(f"  skip {relative} (exists)")
            return False
        return True

    def export_raster(relative: str, image: ee.Image, scale: float) -> None:
        if not wanted(relative):
            return
        grid = grid_for(region_geom.bounds, scale)
        name = Path(relative).stem
        tasks.append((relative, ee.batch.Export.image.toDrive(
            image=image.clip(region).unmask(NODATA, False).toFloat(),
            description=name, fileNamePrefix=name, folder=args.drive_folder,
            crs=CRS_GEO, crsTransform=crs_transform(grid),
            dimensions=f"{grid['width']}x{grid['height']}", maxPixels=1e9,
            fileFormat="GeoTIFF", formatOptions={"noData": NODATA},
        )))

    def export_table(relative: str, collection, file_format: str, selectors=None) -> None:
        name = Path(relative).stem
        options = {"selectors": selectors} if selectors else {}
        tasks.append((relative, ee.batch.Export.table.toDrive(
            collection=collection, description=name, fileNamePrefix=name,
            folder=args.drive_folder, fileFormat=file_format, **options)))

    export_raster("elevation/dem.tif", dem_image(), DEM_SCALE_M)
    flood_grid = grid_for(region_geom.bounds, FLOOD_SCALE_M)
    dem_grid = grid_for(region_geom.bounds, DEM_SCALE_M)
    lst_grid = grid_for(region_geom.bounds, LST_SCALE_M)
    preview = []
    for year in years:
        export_raster(f"lst/lst_{year}.tif", lst_image(year), LST_SCALE_M)
        flood = flood_image(region, year, usable_orbits(region, year))
        if wanted(f"flood/flood_{year}.geojson"):
            polygons = zones.map(lambda zone: vectorize(flood, zone.geometry(), flood_grid)
                                 .map(lambda f: f.set("district_id", zone.get("district_id"),
                                                      "year", year))).flatten()
            export_table(f"flood/flood_{year}.geojson", polygons, "GeoJSON")

        stats = zones
        for name, image, grid in (
            ("mean_elevation_m", dem_mosaic(), dem_grid),
            ("mean_lst_c", lst_image(year), lst_grid),
            ("flood_area_pct", flood.unmask(0).multiply(100), flood_grid),
        ):
            stats = image.rename(name).reduceRegions(
                collection=stats, reducer=ee.Reducer.mean().setOutputs([name]),
                crs=CRS_GEO, crsTransform=crs_transform(grid), tileScale=4)
        preview.append(stats.map(lambda f, y=year: f.set("year", y)))

    if wanted(PREVIEW_PATH.name):
        export_table(
            PREVIEW_PATH.name, ee.FeatureCollection(preview).flatten(), "CSV",
            ["district_id", "district_name_th", "year",
             "mean_elevation_m", "mean_lst_c", "flood_area_pct"])

    for _, task in tasks:
        with_retry(task.start)
    print(f"Started {len(tasks)} tasks. Monitor: https://code.earthengine.google.com/tasks")
    print(f"When they finish, copy from the Drive folder '{args.drive_folder}':")
    for relative, _ in tasks:
        print(f"  {Path(relative).name} -> {RAW_DIR / relative}")
    print("Then run again with --method direct (without --overwrite) to verify the files.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True, help="Google Cloud project ID with Earth Engine")
    parser.add_argument("--years", nargs=2, type=int, default=[FIRST_YEAR, LAST_YEAR],
                        metavar=("START", "END"))
    parser.add_argument("--method", choices=("direct", "drive"), default="direct")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--workers", type=int, default=8, help="parallel district requests")
    parser.add_argument("--drive-folder", default="bkk_gee_raw")
    args = parser.parse_args()
    start, end = args.years
    if not FIRST_YEAR <= start <= end <= LAST_YEAR:
        parser.error(f"--years must lie within {FIRST_YEAR} {LAST_YEAR}")
    return args


def main() -> None:
    args = parse_args()
    districts = load_districts()
    try:
        url = ("https://earthengine-highvolume.googleapis.com"
               if args.method == "direct" else None)
        # The URL is positional because its keyword name differs between library versions.
        ee.Initialize("persistent", url, project=args.project)
    except ee.EEException as error:
        raise SystemExit(f"Earth Engine initialization failed: {error}\n"
                         "Run: earthengine authenticate") from error

    years = list(range(args.years[0], args.years[1] + 1))
    runner = run_direct if args.method == "direct" else run_drive
    runner(args, districts, study_region(districts), years)


if __name__ == "__main__":
    main()
