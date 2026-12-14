# Bangkok & Vicinity Livability Risk Map
### แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล

An interactive geospatial decision-support app that helps prospective homebuyers compare long-term residential environmental risk across **79 districts (เขต / อำเภอ)** in Bangkok and five surrounding provinces, covering **2016–2030**: 2016–2025 historical data plus 2026–2030 trend forecasts.

**Stack:** Python · GeoPandas · Rasterio · Google Earth Engine · scikit-learn · Streamlit · Folium · Plotly

---

## Live demo and screenshots

**Live app:** https://bkk-livability-risk-map-wrszqzgmambwisws4tdiw5.streamlit.app

The app's interface is in Thai, for its intended users.

### Home and the five safest districts
![Home page with the five safest districts ranked as score cards](docs/screenshots/home.png)

### Interactive risk map and district panel
![Choropleth risk map beside the selected district's score and measured values](docs/screenshots/map.png)

### Multi-district comparison
Score cards for the selected districts (here with flood concern set to high):

![Score cards comparing three districts](docs/screenshots/compare1.png)

Radar profiles and 2016–2030 trends:

![Radar chart and 15-year trend lines for three districts](docs/screenshots/compare2.png)

Measured physical values:

![Table of measured physical values for three districts](docs/screenshots/compare3.png)

---

## Overview and objectives

Buying a home is a decision measured in decades, but the environmental data that matters is scattered across satellites, government registries, monitoring stations and engineering papers. This project brings it into one comparable view.

| Objective | What the app does |
|---|---|
| Compare areas fairly | Scores all 79 districts 0–100 on five hazards, on one scale across districts and years |
| Respect personal priorities | Lets each buyer weight hazards by how much they worry about them (ความกังวล) |
| Look ahead | Extends historical trends to 2030 |
| Turn numbers into action | Gives construction and site-inspection advice for a district's three highest risks |

| Province | จังหวัด | Districts |
|---|---|---|
| Bangkok | กรุงเทพมหานคร | 50 |
| Samut Prakan | สมุทรปราการ | 6 |
| Nonthaburi | นนทบุรี | 6 |
| Pathum Thani | ปทุมธานี | 7 |
| Nakhon Pathom | นครปฐม | 7 |
| Samut Sakhon | สมุทรสาคร | 3 |
| **Total** | | **79** |

---

## Problems and data challenges

### 1. Sparse ground stations
Point measurements do not line up with district boundaries.

- **Land motion:** only **7 GNSS stations** (UNR Nevada Geodetic Laboratory) fall within the study area and its surrounding buffer.
- **PM 2.5:** annual station coverage ranges from **5 stations in 2016 to 85 in 2025**.

**Approach:** inverse-distance-squared interpolation (IDW, up to 8 nearest stations) onto a 500 m sample grid inside each district, averaged per district. This gives every district a comparable estimate, but interpolation does not add information: early-year PM 2.5 and all GNSS land-motion values are coarse.

### 2. Uncalibrated subsidence and noisy literature
A few GNSS stations cannot capture localised compaction of the **Bangkok Soft Clay**. Better evidence existed in Thai engineering papers, mixed in `data/raw/land/` with national-scale reports and unrelated files, and with key numbers locked in prose, tables and figures.

**Approach:** curate four source documents, extract their measurements with traceable provenance, and blend them into the interpolated rates according to how recent and how precise each one is.

### 3. Raw numbers are not advice
"1.2 cm/yr" or "37 °C surface temperature" does not tell a buyer what to check.

**Approach:** rank each district's hazards and show concrete steps for the top three, including geotechnical guidance on pile foundations.

---

## Solutions, calibration pipeline and outcomes

### Literature curation and extraction
[`etl/extract_subsidence_studies.py`](etl/extract_subsidence_studies.py) produces **125 records** in `cm/yr` (positive = sinking) from four sources:

| Source file | Method | Period | Contribution |
|---|---|---|---|
| `Final_NCCE19.pdf` | TerraSAR-X InSAR and levelling | 2009–2012 | 28-benchmark table and named-district zone rates |
| `GTE44_670.pdf` | Sentinel-1 InSAR | 2018–2019 | Lat Krabang industrial estate, soil profile |
| `phumiphan,+SGI14_Full+Paper.pdf` | Sentinel-1 InSAR | 2018–2021 | Nakhon Pathom and Samut Sakhon sites |
| Department of Groundwater Resources (DGR) report, B.E. 2555: รายงานสถานการณ์น้ำบาดาลในกรุงเทพมหานครและปริมณฑล ปี พ.ศ. 2555 (`e0b8a3….pdf`) | Levelling | 1978–2010 | Cumulative subsidence classes, depth of compaction |

Engineering details that make the extraction auditable:

- The 28-benchmark table is parsed from the PDF. The script fails if it does not find exactly 28.
- Values that do not survive text extraction are transcribed by hand. For `GTE44`, `SGI14` and the `NCCE19` zone rates, the script checks that key literals are still present in the source PDF. The DGR values were read from page images and are not machine-checked.
- Benchmark positions were digitised from a figure (expected error of a few hundred metres). Benchmarks within 300 m of another district are flagged.
- Each district uses only its strongest evidence tier (point, then zone, then cluster), and the newest study within that tier.

### Spatial mapping and weighted calibration
The extraction script maps benchmarks and study zones to `district_id`. [`etl/build_historical_data.py`](etl/build_historical_data.py) then moves the interpolated GNSS rate toward the literature rate:

```
rate = gnss_idw + weight × (literature − gnss_idw)
```

| Evidence | Weight | Districts |
|---|---|---|
| Measured within 2016–2025 | **100%** | 3 |
| Benchmarks or zone rates from before 2016 | **50%** | 15 |
| 2006–2010 cumulative subsidence classes | **25%** | 9 |
| No study: GNSS interpolation only | 0% | 52 |

The weights are **judgement calls**, not fitted parameters: older and coarser evidence moves a district less.

### Outcomes

- **Empirical calibration for 27 of 79 districts.** The other 52 keep the IDW estimate. No smoothing is applied between the two groups, so steps at district boundaries are possible.
- **Material changes where evidence disagreed with interpolation** (2025 values):

  | District | Rate before → after (cm/yr) | Subsidence score before → after |
  |---|---|---|
  | อำเภอเมืองสมุทรปราการ (Mueang Samut Prakan) | 0.20 → 1.23 | 57.7 → 90.8 |
  | อำเภอเมืองปทุมธานี (Mueang Pathum Thani) | 0.27 → 0.96 | 64.3 → 75.0 |
  | อำเภอเมืองนครปฐม (Mueang Nakhon Pathom) | 0.30 → 0.23 | 53.0 → 25.9 |

  Scores combine subsidence rate and ground elevation, and are normalised across all districts.

- **Engineering-grounded advice** in `ADVICE["subsidence_risk_score"]` ([`app/app.py`](app/app.py)):
  - Check that piles pass through the soft clay (about **0–15/20 m**) into sand or very stiff clay, roughly **20–40 m or deeper**, as confirmed by an engineer's borehole survey.
  - About **75–94%** of compaction occurred in the shallow **0–50 m** layer at the two monitoring sites reported (Samut Sakhon City Hall and Chulalongkorn University, 2009 study).
  - For resale homes: ask for foundation drawings and pile lengths, then inspect for cracks, tilting and gaps around the building.
- **Transparent lineage.** The app states its sources, calibration coverage and the elevation caveat: Copernicus DEM heights are referenced to the **EGM2008** geoid and have not been corrected with Thailand's national geoid model (Royal Thai Survey Department, 2017). The data contract is in [`docs/SCHEMA.md`](docs/SCHEMA.md).

---

## Application features

[`app/app.py`](app/app.py) has two tabs: **แผนที่วิเคราะห์ความเสี่ยงรายเขต** (district risk map) and **เปรียบเทียบหลายพื้นที่** (compare areas).

- **Choropleth risk map (Folium).** Click a district or pick it from a list. The selection outline is a separate layer, so the map does not reload.
- **Personal concern weighting.** Each hazard has four levels, `ไม่กังวล` (none), `น้อย` (low), `ปานกลาง` (medium, default) and `มาก` (high). The composite score recalculates immediately. If every hazard is `ไม่กังวล`, equal weights are used.

  | Hazard | ปัจจัย |
  |---|---|
  | Flooding | น้ำท่วมซ้ำซาก |
  | Land subsidence and low elevation | แผ่นดินทรุดและพื้นที่ต่ำ |
  | Urban heat island (land surface temperature) | ความร้อนสะสม (UHI) |
  | Industrial factory density | ความหนาแน่นโรงงานอุตสาหกรรม |
  | PM 2.5 | ฝุ่น PM 2.5 |

- **Rankings.** Five safest districts as cards with their 2030 score, plus an expandable table of the five riskiest. Both follow the province and year filters and your weights.
- **District deep dive (Plotly).** Donut score gauge, measured physical values, five-axis radar chart, and a 2016–2030 trend chart with historical (solid) and forecast (dashed) lines.
- **Multi-district comparison.** Two or more districts side by side: score cards, overlaid radar profiles, trend lines and a table of measured values.
- **Homebuyer advice.** Guidance for the selected district's three highest-scoring hazards.

---

## Analytical methodology

```mermaid
flowchart LR
    A[Satellite, station,<br/>registry and literature data] --> B[1. IDW interpolation<br/>+ literature calibration]
    B --> C[2. Zonal statistics<br/>79 districts]
    C --> D[3. Min-max scoring<br/>0–100]
    D --> E[4. Damped trend<br/>forecast 2026–2030]
    E --> F[5. K-Means<br/>4 risk clusters]
    F --> G[Streamlit app]
```

1. **Spatial interpolation and calibration.** IDW for land motion and PM 2.5, then the literature calibration above.
2. **Zonal statistics.** Elevation, land surface temperature, flooded area share and factory counts per district. Areas and distances are computed in EPSG:32647 (UTM 47N).
3. **Min-max normalisation.** Bounds are fitted once on all 2016–2025 rows and reused for forecasts, so scores are comparable over time. Factory density is log-transformed first. The subsidence score is half sinking rate and half low elevation.
4. **Damped linear trend forecast.** A Ridge fit on 2016–2025 gives each district's 2025 level and slope; the slope is damped by 0.85 per forecast year. Elevation continues to drop by the forecast subsidence.
5. **K-Means clustering.** `k = 4`, `random_state = 42`, fitted on the five historical factor scores and ordered from `ความเสี่ยงต่ำ` (low) to `ความเสี่ยงสูงมาก` (very high). Clusters do not change with user weights.

The ETL and forecast scripts validate their outputs against [`docs/SCHEMA.md`](docs/SCHEMA.md) (columns, ranges, keys, geometry) and stop before writing if a check fails.

---

## Repository structure

```
bkk-livability-risk-map/
├── app/
│   └── app.py                          # Streamlit app
├── etl/
│   ├── fetch_gee_satellite_data.py     # DEM, LST, flood layers (Earth Engine)
│   ├── fetch_open_data.py              # PM 2.5 and factory registry (public APIs)
│   ├── prepare_subsidence.py           # GNSS velocities → point CSV
│   ├── extract_subsidence_studies.py   # Literature → district reference table
│   └── build_historical_data.py        # Spatial ETL, calibration, scoring, clustering
├── models/
│   └── forecast_and_cluster.py         # 2026–2030 forecast
├── data/
│   ├── processed/                      # Committed: the app reads only these
│   │   ├── districts.geojson           # 79 district boundaries
│   │   └── hazard_trends.csv           # 1,185 rows (79 districts × 15 years)
│   ├── raw/                            # Not committed: source inputs
│   └── interim/                        # Not committed: extraction outputs
├── docs/
│   └── SCHEMA.md                       # Data contract, v1.0.0
├── .streamlit/config.toml              # Theme
└── requirements.txt
```

---

## How to run

### Run the app
The processed data is committed, so no API keys or raw files are needed. Requires **Python 3.11 or newer**. Run from the project root.

```bash
git clone https://github.com/vulpespd/bkk-livability-risk-map.git
cd bkk-livability-risk-map
python -m venv .venv
```

Activate the environment:

```powershell
.venv\Scripts\Activate.ps1      # Windows PowerShell
```

```bash
source .venv/bin/activate       # macOS / Linux
```

Then install and start:

```bash
pip install -r requirements.txt
streamlit run app/app.py
```

### Rebuild the data (optional)
Rebuilding needs inputs that are **not in the repository**:

| Input | Where it goes | How to get it |
|---|---|---|
| District boundaries | `data/raw/boundaries/` | [chingchai/OpenGISData-Thailand](https://github.com/chingchai/OpenGISData-Thailand) `districts.geojson` |
| DEM, LST, flood layers | `data/raw/elevation/`, `lst/`, `flood/` | Script below; needs a Google Cloud project with Earth Engine |
| PM 2.5 and factories | `data/raw/pm25/`, `factories/` | Script below; `OPENAQ_API_KEY` is optional but may be needed for full year coverage |
| GNSS velocities | `data/raw/subsidence/midas_velocities.txt` | MIDAS velocity file from the Nevada Geodetic Laboratory |
| Four subsidence PDFs | `data/raw/land/` | Obtain from their publishers (not redistributed here) |

The literature step also needs `pdftotext` (from Poppler, also bundled with Git for Windows) on your `PATH`.

```bash
# 1. Fetch inputs
earthengine authenticate
python etl/fetch_gee_satellite_data.py --project YOUR_GCP_PROJECT
python etl/fetch_open_data.py
python etl/prepare_subsidence.py

# 2. Extract literature measurements
python -m etl.extract_subsidence_studies

# 3. Calibrate, score and cluster (2016–2025)
python -m etl.build_historical_data

# 4. Forecast 2026–2030
python -m models.forecast_and_cluster
```

Step 3 rewrites `data/processed/` with historical rows only, so always run step 4 after it.

---

## Data sources and limitations

This table mirrors the one inside the app (แหล่งที่มาของข้อมูลและระเบียบวิธีวิเคราะห์).

| Factor | Source | Interpretation limits |
|---|---|---|
| Flood | Wet-season inundation extent from Sentinel-1 SAR radar imagery | Limited detection in dense urban areas; may include flooded rice paddies |
| Subsidence and low elevation | Copernicus DEM (GLO-30); vertical GNSS velocities from UNR NGL, calibrated with InSAR and levelling studies (Royal Thai Survey Department, DGR, National Convention on Civil Engineering paper) | One rate is used for every historical year; 27 of 79 districts calibrated, with older or coarser studies weighted less; the DEM includes building and tree canopy height |
| Heat | Annual mean daytime MODIS Land Surface Temperature (MOD11A2) | Surface temperature, not air temperature |
| Industrial factories | Department of Industrial Works class 2 and 3 factory registries | District-level only; excludes factories inside industrial estates and factories that have closed |
| PM 2.5 | Annual means from Pollution Control Department (PCD) stations, plus OpenAQ only where PCD has not published | Number of stations differs by year |

**Also keep in mind**

- Forecasts extend past trends. They are not guarantees of future events.
- Scores are relative within this study area, not absolute safety ratings.
- Results are district averages, not plot-level assessments. Survey the site and consult an engineer or architect before buying or building.
