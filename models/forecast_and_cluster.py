"""Forecast 2026-2030 hazard metrics per district (docs/SCHEMA.md v1.0.0).

Each metric follows a damped linear trend: a Ridge fit on 2016-2025 gives the 2025 level
and slope, and the slope fades by DAMPING each forecast year. Scores and clusters reuse
the bounds and K-Means model fitted on the historical rows.

Run from the project root:  python -m models.forecast_and_cluster
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

from etl.build_historical_data import (
    CLUSTER_LABELS_TH,
    CSV_COLUMNS,
    RAW_METRICS,
    assign_clusters,
    compute_scores,
)

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "processed" / "hazard_trends.csv"
GEOJSON_PATH = ROOT / "data" / "processed" / "districts.geojson"
BOUNDS_PATH = ROOT / "models" / "artifacts" / "minmax_bounds.joblib"
KMEANS_PATH = ROOT / "models" / "artifacts" / "kmeans_risk.joblib"

HISTORICAL_YEARS = list(range(2016, 2026))
FORECAST_YEARS = list(range(2026, 2031))
N_DISTRICTS = 79
RIDGE_ALPHA = 1.0
DAMPING = 0.85
RANDOM_SEED = 42
MAX_GEOJSON_BYTES = 15 * 1024 * 1024
TREND_METRICS = [
    "flood_area_pct",
    "subsidence_rate_cm_yr",
    "mean_lst_c",
    "factory_count",
    "pm25_mean_ugm3",
]


def check(condition, message: str) -> None:
    if not condition:
        raise AssertionError(f"Validation failed: {message}")


def load_historical() -> pd.DataFrame:
    """Historical rows only, so that re-running never duplicates forecast rows."""
    trends = pd.read_csv(CSV_PATH, dtype={"district_id": str})
    check(list(trends.columns) == CSV_COLUMNS, "unexpected columns in the input CSV")
    historical = trends[trends["data_type"] == "historical"]
    historical = historical.sort_values(["district_id", "year"]).reset_index(drop=True)
    check(
        len(historical) == N_DISTRICTS * len(HISTORICAL_YEARS),
        f"expected 790 historical rows, got {len(historical)}",
    )
    check(historical["district_id"].nunique() == N_DISTRICTS, "expected 79 districts")
    check(
        all(list(g["year"]) == HISTORICAL_YEARS for _, g in historical.groupby("district_id")),
        "every district needs each year 2016-2025 exactly once",
    )
    check(not historical.isna().any().any(), "null values in historical rows")
    return historical


def load_districts() -> list[dict]:
    return json.loads(GEOJSON_PATH.read_text(encoding="utf-8"))["features"]


def damped_trend(values: np.ndarray) -> np.ndarray:
    """Project a (years, metrics) history to (forecast years, metrics)."""
    last_year = HISTORICAL_YEARS[-1]
    x = np.array(HISTORICAL_YEARS, dtype=float).reshape(-1, 1) - last_year
    model = Ridge(alpha=RIDGE_ALPHA, random_state=RANDOM_SEED).fit(x, values)
    level = model.intercept_  # fitted value in the last historical year
    slope = model.coef_[:, 0]
    horizon = np.array(FORECAST_YEARS) - last_year
    damped_steps = np.cumsum(DAMPING ** horizon.astype(float))
    return level + np.outer(damped_steps, slope)


def forecast_district(district_id: str, history: pd.DataFrame, area_sqkm: float) -> pd.DataFrame:
    projected = damped_trend(history[TREND_METRICS].to_numpy(dtype=float))
    out = pd.DataFrame(projected, columns=TREND_METRICS)
    out.insert(0, "district_id", district_id)
    out.insert(1, "year", FORECAST_YEARS)
    out.insert(2, "data_type", "forecast")

    for column in TREND_METRICS:
        low, high, decimals = RAW_METRICS[column]
        out[column] = out[column].clip(low, high).round(decimals)
    out["factory_count"] = out["factory_count"].astype("int32")

    decimals = RAW_METRICS["factory_density_sqkm"][2]
    out["factory_density_sqkm"] = (out["factory_count"] / area_sqkm).round(decimals)

    # Elevation carries on from 2025 and drops by each year's subsidence.
    low, high, decimals = RAW_METRICS["mean_elevation_m"]
    elevation = float(history["mean_elevation_m"].iloc[-1])
    elevations = []
    for rate_cm_yr in out["subsidence_rate_cm_yr"]:
        elevation = float(np.clip(elevation - rate_cm_yr / 100.0, low, high))
        elevations.append(elevation)
    out["mean_elevation_m"] = np.round(elevations, decimals)
    return out


def build_forecast(historical: pd.DataFrame, areas: dict[str, float]) -> pd.DataFrame:
    missing = sorted(set(historical["district_id"]) - set(areas))
    check(not missing, f"districts missing from districts.geojson: {missing}")
    frames = [
        forecast_district(district_id, history, areas[district_id])
        for district_id, history in historical.groupby("district_id", sort=True)
    ]
    return pd.concat(frames, ignore_index=True)


def validate(trends: pd.DataFrame, features: list[dict]) -> None:
    """SCHEMA.md section 5."""
    all_years = set(HISTORICAL_YEARS + FORECAST_YEARS)
    geo_ids = [f["properties"]["district_id"] for f in features]

    check(list(trends.columns) == CSV_COLUMNS and len(CSV_COLUMNS) == 18, "column names or order")
    check(len(trends) == N_DISTRICTS * len(all_years), f"expected 1185 rows, got {len(trends)}")
    check(not trends.duplicated(["district_id", "year"]).any(), "duplicate (district_id, year)")
    check(
        all(years == all_years for years in trends.groupby("district_id")["year"].agg(set)),
        "a district is missing years",
    )
    check(set(trends["district_id"]) == set(geo_ids), "district_id mismatch between files")
    check(set(trends["data_type"]) == {"historical", "forecast"}, "unknown data_type value")
    check(
        ((trends["data_type"] == "forecast") == (trends["year"] >= FORECAST_YEARS[0])).all(),
        "data_type must be forecast if and only if year >= 2026",
    )
    check(not trends.isna().any().any(), "null values in hazard_trends")
    for column, (low, high, _) in RAW_METRICS.items():
        check(
            np.isfinite(trends[column]).all() and trends[column].between(low, high).all(),
            f"{column} outside [{low}, {high}]",
        )
    for column in [c for c in CSV_COLUMNS if c.endswith("_score")]:
        check(trends[column].between(0, 100).all(), f"{column} outside [0, 100]")
    check(trends["risk_cluster_id"].isin(CLUSTER_LABELS_TH).all(), "unknown risk_cluster_id")
    check(
        (trends["risk_cluster_th"] == trends["risk_cluster_id"].map(CLUSTER_LABELS_TH)).all(),
        "risk_cluster_th does not match risk_cluster_id",
    )

    check(len(features) == N_DISTRICTS and len(set(geo_ids)) == N_DISTRICTS, "expected 79 features")
    check(
        all(v is not None for f in features for v in f["properties"].values()),
        "null property in districts.geojson",
    )
    check(GEOJSON_PATH.stat().st_size < MAX_GEOJSON_BYTES, "districts.geojson is 15 MB or more")
    # RFC 7946 GeoJSON is EPSG:4326, so the coordinates themselves are checked.
    import geopandas as gpd

    districts = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
    check((districts.is_valid & ~districts.is_empty).all(), "invalid or empty geometry")
    minx, miny, maxx, maxy = districts.total_bounds
    check(97 < minx < maxx < 106 and 5 < miny < maxy < 21, "coordinates are not lon/lat in Thailand")


def main() -> None:
    historical = load_historical()
    features = load_districts()
    areas = {f["properties"]["district_id"]: f["properties"]["area_sqkm"] for f in features}
    bounds = joblib.load(BOUNDS_PATH)
    kmeans = joblib.load(KMEANS_PATH)

    forecast = assign_clusters(compute_scores(build_forecast(historical, areas), bounds), kmeans)
    trends = (
        pd.concat([historical[CSV_COLUMNS], forecast[CSV_COLUMNS]], ignore_index=True)
        .astype({"year": "int16", "factory_count": "int32", "risk_cluster_id": "int8"})
        .sort_values(["district_id", "year"])
        .reset_index(drop=True)
    )
    validate(trends, features)

    # Write to a temporary file first so a failed write cannot corrupt the CSV.
    temporary = CSV_PATH.with_suffix(".csv.tmp")
    trends.to_csv(temporary, index=False, encoding="utf-8", lineterminator="\n")
    os.replace(temporary, CSV_PATH)

    print("All validation checks passed.")
    print(f"  {CSV_PATH}  ({len(trends)} rows: {len(historical)} historical, {len(forecast)} forecast)")
    print("  forecast rows per cluster:", forecast["risk_cluster_id"].value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()
