# Data Schema — bkk-livability-risk-map

Schema version: **1.0.0** (locked). Any change to a column name, type, unit or allowed value requires a version bump and an entry in the changelog at the end of this file.

## 1. Conventions

| Item | Rule |
|---|---|
| Naming | `snake_case`, English, ASCII only, for all files, folders and column names |
| Thai labels | Stored only in columns ending in `_th` (UTF-8). Every other column is English or numeric |
| Join key | `district_id` (string) links `districts.geojson` ↔ `hazard_trends.csv` |
| CRS | Output geometry in **EPSG:4326** (WGS 84). Area and distance calculations are done in **EPSG:32647** (UTM zone 47N) before reprojecting |
| Encoding | UTF-8, no BOM, LF line endings |
| CSV format | Comma separator, `.` decimal point, header row, no index column, empty cell = null |
| Spatial unit | District (Khet / Amphoe), ADM2 level, 79 units |
| Time | Calendar year (Jan–Dec). Historical 2016–2025, forecast 2026–2030 |

## 2. Spatial scope

| province_id | province_name_en | province_name_th | Districts |
|---|---|---|---|
| `10` | Bangkok | กรุงเทพมหานคร | 50 |
| `11` | Samut Prakan | สมุทรปราการ | 6 |
| `12` | Nonthaburi | นนทบุรี | 6 |
| `13` | Pathum Thani | ปทุมธานี | 7 |
| `73` | Nakhon Pathom | นครปฐม | 7 |
| `74` | Samut Sakhon | สมุทรสาคร | 3 |
| | **Total** | | **79** |

IDs follow the Thai Department of Provincial Administration (DOPA) codes: 2-digit province code and 4-digit district code (e.g. Phra Nakhon = `1001`, Mueang Nonthaburi = `1201`).

## 3. `data/processed/districts.geojson`

Static geometry. One Feature per district, 79 Features in one `FeatureCollection`. No time-varying values are stored here.

| Column | Type | Unit | Nullable | Example | Description |
|---|---|---|---|---|---|
| `district_id` | string (4 chars) | – | No | `"1001"` | DOPA district code. Primary key |
| `province_id` | string (2 chars) | – | No | `"10"` | DOPA province code. Equals `district_id[:2]` |
| `district_name_th` | string | – | No | `"พระนคร"` | Official Thai district name, without the `เขต` / `อำเภอ` prefix |
| `district_name_en` | string | – | No | `"Phra Nakhon"` | RTGS romanised name, without `Khet` / `Amphoe` prefix |
| `province_name_th` | string | – | No | `"กรุงเทพมหานคร"` | Official Thai province name, without the `จังหวัด` prefix |
| `province_name_en` | string | – | No | `"Bangkok"` | English province name |
| `area_sqkm` | float64 | km² | No | `5.536` | Area computed in EPSG:32647, rounded to 3 decimals |
| `geometry` | MultiPolygon | degrees (EPSG:4326) | No | – | District boundary. Single Polygons are promoted to MultiPolygon |

**Size and quality rules**

- File size < 15 MB (target < 5 MB). Simplify with topology-preserving simplification (tolerance about 0.0001°, ~10 m) and round coordinates to 6 decimals.
- Geometries must be valid (`is_valid == True`) and non-empty.
- `district_id` is unique. Exactly 79 Features.
- Property order in each Feature follows the table above.

## 4. `data/processed/hazard_trends.csv`

Long-format panel. One row per (`district_id`, `year`). Expected rows: 79 districts × 15 years = **1,185**.

### 4.1 Key and metadata columns

| Column | Type | Unit | Nullable | Allowed values | Description |
|---|---|---|---|---|---|
| `district_id` | string (4 chars) | – | No | Any `district_id` in `districts.geojson` | Foreign key to geometry. Read with `dtype={"district_id": str}` to keep leading characters |
| `year` | int16 | year | No | 2016–2030 | Calendar year |
| `data_type` | string | – | No | `historical`, `forecast` | `historical` for 2016–2025, `forecast` for 2026–2030 |

### 4.2 Raw metrics

| Column | Type | Unit | Nullable | Valid range | Factor | Description |
|---|---|---|---|---|---|---|
| `flood_area_pct` | float64 | % of district area | No | 0–100 | Flood | Share of district area inundated at least once during the year |
| `subsidence_rate_cm_yr` | float64 | cm/yr | No | -5 to 15 | Subsidence | Mean vertical land motion rate. **Positive = sinking**, negative = uplift. GNSS interpolation, calibrated against published InSAR and levelling studies where a district has them |
| `mean_elevation_m` | float64 | m above MSL | No | -5 to 50 | Subsidence | Mean ground elevation, adjusted each year by cumulative subsidence from the baseline DEM |
| `mean_lst_c` | float64 | °C | No | 20–50 | Heat | Annual mean daytime Land Surface Temperature |
| `factory_count` | int32 | factories | No | ≥ 0 | Industrial | Registered factories active at year end |
| `factory_density_sqkm` | float64 | factories/km² | No | ≥ 0 | Industrial | `factory_count / area_sqkm` |
| `pm25_mean_ugm3` | float64 | µg/m³ | No | 0–150 | Air quality | Annual mean PM2.5 concentration |

Forecast rows (2026–2030) hold model-predicted values in the same columns and units.

### 4.3 Normalized risk scores

All scores are float64 in the range **0–100**, where **0 = lowest risk** and **100 = highest risk**, rounded to 2 decimals, never null.

| Column | Inputs | Direction | Formula |
|---|---|---|---|
| `flood_risk_score` | `flood_area_pct` | Higher = more risk | `minmax(flood_area_pct)` |
| `subsidence_risk_score` | `subsidence_rate_cm_yr`, `mean_elevation_m` | Faster sinking and lower ground = more risk | `0.5 × minmax(subsidence_rate_cm_yr) + 0.5 × (100 − minmax(mean_elevation_m))` |
| `heat_risk_score` | `mean_lst_c` | Higher = more risk | `minmax(mean_lst_c)` |
| `industrial_risk_score` | `factory_density_sqkm` | Higher = more risk | `minmax(factory_density_sqkm)` |
| `pm25_risk_score` | `pm25_mean_ugm3` | Higher = more risk | `minmax(pm25_mean_ugm3)` |
| `overall_risk_score` | The five scores above | Higher = more risk | Weighted mean, default equal weights of 0.20 each |

**Normalization rules**

- `minmax(x) = 100 × (x − min) / (max − min)`, clipped to [0, 100].
- `min` and `max` are fitted **once on all historical rows (2016–2025, all 79 districts)** and then applied unchanged to forecast rows, so scores are comparable across districts and across years. Forecast values beyond the historical range are clipped to 0 or 100.
- `factory_density_sqkm` is log-transformed (`log1p`) before `minmax` to limit the effect of extreme industrial estates.
- If `max == min` for a metric, its score is 0 for every row.

### 4.4 Risk cluster

| Column | Type | Nullable | Allowed values | Description |
|---|---|---|---|---|
| `risk_cluster_id` | int8 | No | 0, 1, 2, 3 | Cluster index, ordered by ascending mean `overall_risk_score` of the cluster centroid (0 = lowest risk) |
| `risk_cluster_th` | string | No | See mapping | Thai label for the UI |

| `risk_cluster_id` | `risk_cluster_th` | English meaning (docs only) |
|---|---|---|
| 0 | `ความเสี่ยงต่ำ` | Low risk |
| 1 | `ความเสี่ยงปานกลาง` | Moderate risk |
| 2 | `ความเสี่ยงสูง` | High risk |
| 3 | `ความเสี่ยงสูงมาก` | Very high risk |

Clusters are fitted with K-Means (k = 4, `random_state = 42`) on the five factor scores of historical rows, then the fitted model assigns clusters to every row, including forecasts. The mapping from `risk_cluster_id` to `risk_cluster_th` is fixed by the table above.

### 4.5 Column order

```
district_id,year,data_type,
flood_area_pct,subsidence_rate_cm_yr,mean_elevation_m,mean_lst_c,factory_count,factory_density_sqkm,pm25_mean_ugm3,
flood_risk_score,subsidence_risk_score,heat_risk_score,industrial_risk_score,pm25_risk_score,overall_risk_score,
risk_cluster_id,risk_cluster_th
```

(18 columns, written as one header line.)

### 4.6 Example rows

```csv
district_id,year,data_type,flood_area_pct,subsidence_rate_cm_yr,mean_elevation_m,mean_lst_c,factory_count,factory_density_sqkm,pm25_mean_ugm3,flood_risk_score,subsidence_risk_score,heat_risk_score,industrial_risk_score,pm25_risk_score,overall_risk_score,risk_cluster_id,risk_cluster_th
1001,2025,historical,2.15,0.80,1.42,36.84,12,2.168,24.60,2.15,38.47,71.20,18.33,44.10,34.85,1,ความเสี่ยงปานกลาง
7401,2030,forecast,18.40,2.60,0.55,35.10,1843,3.743,31.25,18.40,81.92,63.05,77.48,61.30,60.43,3,ความเสี่ยงสูงมาก
```

## 5. Validation checks

ETL must fail if any check fails.

1. `hazard_trends.csv` has exactly the 18 columns in section 4.5, in that order.
2. (`district_id`, `year`) is unique, and every `district_id` has all 15 years.
3. Every `district_id` in `hazard_trends.csv` exists in `districts.geojson`, and vice versa.
4. `data_type == "historical"` if and only if `year <= 2025`.
5. No nulls in any column of either file.
6. Every raw metric is within its valid range in section 4.2.
7. Every `*_score` column is within [0, 100].
8. `risk_cluster_th` matches `risk_cluster_id` per the mapping in section 4.4.
9. `districts.geojson` is EPSG:4326, has 79 valid Features, and is smaller than 15 MB.

## 6. Changelog

| Version | Date | Change |
|---|---|---|
| 1.0.0 | 2026-12-11 | Initial locked schema |
