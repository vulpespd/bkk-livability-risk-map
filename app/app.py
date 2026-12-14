"""แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล (docs/SCHEMA.md v1.0.0)

รันจากโฟลเดอร์หลักของโปรเจกต์:  streamlit run app/app.py
"""

from __future__ import annotations

import json
from html import escape
from itertools import cycle
from pathlib import Path

import folium
import geopandas as gpd
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from branca.colormap import LinearColormap
from streamlit_folium import st_folium

ROOT = Path(__file__).resolve().parents[1]
GEOJSON_PATH = ROOT / "data" / "processed" / "districts.geojson"
CSV_PATH = ROOT / "data" / "processed" / "hazard_trends.csv"

# ต้องตรงกับ USE_MOCK_DATA ใน etl/build_historical_data.py ที่ใช้สร้างข้อมูล
IS_MOCK_DATA = False

ALL_PROVINCES = "ทั้งหมด (กรุงเทพฯ และปริมณฑล)"
BANGKOK_ID = "10"
FIRST_FORECAST_YEAR = 2026

# คอลัมน์คะแนน -> (ชื่อเต็ม, ชื่อสั้นสำหรับกราฟเรดาร์)
FACTORS = {
    "flood_risk_score": ("น้ำท่วมซ้ำซาก", "น้ำท่วม"),
    "subsidence_risk_score": ("แผ่นดินทรุดและพื้นที่ต่ำ", "ดินทรุด/ที่ต่ำ"),
    "heat_risk_score": ("ความร้อนสะสม (UHI)", "ความร้อน"),
    "industrial_risk_score": ("ความหนาแน่นโรงงานอุตสาหกรรม", "โรงงาน"),
    "pm25_risk_score": ("ฝุ่น PM 2.5", "PM 2.5"),
}

# คอลัมน์ค่าจริง -> (ชื่อ, หน่วย, จำนวนทศนิยม)
RAW_METRICS = {
    "flood_area_pct": ("พื้นที่น้ำท่วม", "%", 2),
    "subsidence_rate_cm_yr": ("อัตราทรุดตัว", "ซม./ปี", 2),
    "mean_elevation_m": ("ความสูงพื้นดิน", "ม.", 2),
    "mean_lst_c": ("อุณหภูมิพื้นผิว", "°C", 1),
    "factory_count": ("จำนวนโรงงาน", "แห่ง", 0),
    "pm25_mean_ugm3": ("ค่าเฉลี่ย PM 2.5", "µg/m³", 1),
}

CLUSTER_COLORS = {0: "green", 1: "yellow", 2: "orange", 3: "red"}
MAP_COLORS = ["#ffffb2", "#fecc5c", "#fd8d3c", "#f03b20", "#bd0026"]
CHART_COLORS = [
    "#2563EB", "#8B5CF6", "#EC4899", "#10B981",
    "#F59E0B", "#06B6D4", "#6366F1", "#64748B",
]
PRIMARY = "#2563EB"
TRACK_COLOR = "#E2E8F0"
GRID_COLOR = "#F1F5F9"
TRANSPARENT = "rgba(0,0,0,0)"
CHART_FONT = "Prompt, sans-serif"
# สีพื้นและสีตัวอักษรของป้ายอันดับ 01–05
RANK_COLORS = [
    ("#DBEAFE", "#1D4ED8"),
    ("#FEF3C7", "#B45309"),
    ("#EDE9FE", "#6D28D9"),
    ("#FFE4E6", "#BE123C"),
    ("#D1FAE5", "#047857"),
]
# สีป้ายกลุ่มความเสี่ยงบนการ์ด เรียงตาม risk_cluster_id
CLUSTER_PILLS = {
    0: ("#DCFCE7", "#166534"),
    1: ("#FEF9C3", "#854D0E"),
    2: ("#FFEDD5", "#9A3412"),
    3: ("#FEE2E2", "#991B1B"),
}
TOP_N = 5
CARDS_PER_ROW = 4
# ระดับความกังวล -> น้ำหนัก
CONCERN_LEVELS = {"ไม่กังวล": 0, "น้อย": 1, "ปานกลาง": 2, "มาก": 3}
DEFAULT_CONCERN = "ปานกลาง"
PLOTLY_CONFIG = {"displayModeBar": False}

# คลาส st-key-card_* มาจาก st.container(border=True, key="card_...")
APP_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Prompt:wght@300;400;500;600;700&display=swap');

.stApp, .stApp h1, .stApp h2, .stApp h3, .stApp h4,
.stApp p, .stApp li, .stApp label, .stApp button, .stApp input {
    font-family: 'Prompt', sans-serif;
}
.stApp { background: #F5F7FA; }
[data-testid='stHeader'] { background: transparent; }
[data-testid='stToolbarActions'], [data-testid='stMainMenu'],
[data-testid='stAppDeployButton'] { display: none; }
[data-testid='stMainBlockContainer'] { padding-top: 3rem; }
[data-testid='stMainBlockContainer'] h1 { font-size: 1.9rem; }

[data-testid='stSidebar'] { background: #FFFFFF; border-right: 1px solid #E2E8F0; }
/* ให้ตัวเลือกทั้ง 4 ระดับอยู่ในบรรทัดเดียว */
[data-testid='stSidebarUserContent'] { padding-left: 0.5rem; padding-right: 0.5rem; }
[data-testid='stSidebar'] [role='radiogroup'] { flex-wrap: nowrap; column-gap: 0.15rem; }
[data-testid='stSidebar'] [role='radiogroup'] label { margin-right: 0; }
[data-testid='stSidebar'] [data-testid='stRadioOption'] > div { gap: 0.25rem; }
[data-testid='stSidebar'] [role='radiogroup'] label p {
    font-size: 0.82rem; white-space: nowrap;
}

[class*='st-key-card_'] {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 16px;
    box-shadow: 0 4px 20px rgba(15, 23, 42, 0.04);
    padding: 1.25rem;
}
[class*='st-key-card_safe_'] { padding: 0.9rem; }
.st-key-card_safe_active { border: 2px solid #2563EB; background: #EFF6FF; }
/* เว้นที่ให้แถบหัวของ Streamlit ตอนเลื่อนมาที่แผงรายละเอียด */
.st-key-card_panel { scroll-margin-top: 4rem; }
[data-testid='stExpander'] details {
    background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 16px;
}
[data-testid='stMetric'] { background: #FFFFFF; border-radius: 12px; }
[data-testid='stMetricLabel'] p { white-space: normal; }
.st-key-card_panel [data-testid='stMetricValue'],
[class*='st-key-card_compare_'] [data-testid='stMetricValue'] { font-size: 1.5rem; }

[data-testid='stTabs'] [role='tablist'] {
    background: #E2E8F0; border-radius: 12px; padding: 4px; gap: 4px; width: fit-content;
}
[data-testid='stTabs'] [role='tab'] {
    height: 2.3rem; padding: 0 1.1rem; border-radius: 9px; color: #475569;
}
[data-testid='stTabs'] [role='tab'][aria-selected='true'] {
    background: #FFFFFF; color: #2563EB; box-shadow: 0 1px 4px rgba(15, 23, 42, 0.12);
}
[data-testid='stTabs'] [data-baseweb='tab-highlight'],
[data-testid='stTabs'] [data-baseweb='tab-border'],
[data-testid='stTabs'] .react-aria-SelectionIndicator { display: none; }

[data-testid^='stBaseButton-secondary'], [data-testid^='stBaseButton-primary'] {
    border-radius: 10px;
}
[data-testid='stBaseButton-secondary']:hover {
    border-color: #2563EB; color: #2563EB; background: #EFF6FF;
}
[data-testid='stBaseButton-secondary']:active,
[data-testid='stBaseButton-primary']:hover,
[data-testid='stBaseButton-primary']:active {
    border-color: #2563EB; color: #FFFFFF; background: #2563EB;
}

.safe-card { display: flex; flex-direction: column; align-items: flex-start; gap: 0.3rem; }
.rank-badge {
    border-radius: 10px; padding: 0.15rem 0.6rem; font-weight: 600; font-size: 0.9rem;
}
.safe-name { font-weight: 600; line-height: 1.35; min-height: 2.7em; color: #0F172A; }
.safe-muted { font-size: 0.8rem; color: #64748B; }
.safe-score { font-size: 1.9rem; font-weight: 700; line-height: 1.2; color: #0F172A; }
.cluster-pill {
    border-radius: 999px; padding: 0.1rem 0.55rem; font-size: 0.72rem; font-weight: 500;
}
</style>
"""

# เกณฑ์คะแนนที่ถือว่าควรระวังเป็นพิเศษ
HIGH_SCORE = 60
MEDIUM_SCORE = 40

ADVICE = {
    "flood_risk_score": [
        "ยกระดับพื้นชั้นล่างให้สูงกว่าระดับน้ำท่วมสูงสุดที่เคยเกิดในซอย โดยสอบถามเพื่อนบ้านหรือสำนักงานเขต/อำเภอ",
        "ตรวจสอบท่อระบายน้ำ จุดสูบน้ำ และลองไปดูหน้างานหลังฝนตกหนักก่อนตัดสินใจซื้อ",
        "ติดตั้งตู้ไฟ ปลั๊ก และคอมเพรสเซอร์แอร์ให้สูงพ้นระดับน้ำ และพิจารณาประกันภัยน้ำท่วม",
    ],
    "subsidence_risk_score": [
        "ตรวจสอบว่าเสาเข็มผ่านชั้นดินเหนียวอ่อน (ลึกจากผิวดินราว 0–15/20 ม.) ลงถึงชั้นทรายชั้นแรกหรือชั้นที่สอง "
        "หรือชั้นดินเหนียวแข็งมาก (ประมาณ 20–40 ม. ขึ้นไป ตามผลเจาะสำรวจดินของวิศวกร) "
        "ไม่ใช่เข็มสั้นที่ค้างอยู่ในดินอ่อน รวมถึงส่วนต่อเติมและโรงจอดรถ",
        "ผลศึกษาชี้ว่าการยุบตัวราว 75–94% เกิดในชั้นดินตื้น (0–50 ม.) โดยเฉพาะดินเหนียวอ่อน "
        "น้ำหนักดินถมและอาคารเป็นปัจจัยเสริมสำคัญ จึงควรเผื่อระดับพื้นบ้าน ไม่ถมดินหนาเกินจำเป็น "
        "และวางระบบระบายน้ำไม่ให้น้ำย้อนเข้าบ้าน",
        "บ้านมือสองควรขอแบบฐานรากและความยาวเสาเข็ม แล้วตรวจรอยร้าว พื้นเอียง ท่อแตก "
        "และรอยแยกระหว่างตัวบ้านกับพื้นรอบบ้าน",
    ],
    "heat_risk_score": [
        "เลือกหลังคาสีอ่อนหรือวัสดุสะท้อนความร้อน และติดตั้งฉนวนกันความร้อนใต้หลังคาพร้อมช่องระบายอากาศ",
        "วางผังบ้านให้ลมผ่านได้ ลดกระจกด้านทิศตะวันตก และเพิ่มกันสาดหรือแผงบังแดด",
        "เพิ่มต้นไม้และพื้นที่ซึมน้ำรอบบ้านแทนการเทคอนกรีตทั้งหมด",
    ],
    "industrial_risk_score": [
        "เลือกทำเลที่มีแนวกันชนจากโรงงาน และตรวจสอบประเภทโรงงานกับผังเมืองรวมในพื้นที่",
        "ลงพื้นที่ทั้งกลางวันและกลางคืนเพื่อสังเกตเสียง กลิ่น ควัน และการจราจรของรถบรรทุก",
        "ตรวจคุณภาพน้ำประปา น้ำบาดาล และคลองใกล้เคียงก่อนใช้อุปโภคบริโภค",
    ],
    "pm25_risk_score": [
        "ติดตั้งเครื่องฟอกอากาศไส้กรอง HEPA ให้เหมาะกับขนาดห้อง โดยเฉพาะห้องนอน",
        "พิจารณาระบบเติมอากาศแรงดันบวก (Positive Pressure) ที่กรองอากาศก่อนเข้าบ้าน",
        "เลือกประตูหน้าต่างที่ปิดได้สนิท และเลี่ยงทำเลติดถนนใหญ่หรือจุดเผาในที่โล่ง",
    ],
}


@st.cache_data(show_spinner="กำลังโหลดแผนที่เขต/อำเภอ...")
def load_districts() -> gpd.GeoDataFrame:
    gdf = gpd.read_file(GEOJSON_PATH)
    gdf["district_id"] = gdf["district_id"].astype(str)
    gdf["province_id"] = gdf["province_id"].astype(str)
    prefix = gdf["province_id"].eq(BANGKOK_ID).map({True: "เขต", False: "อำเภอ"})
    gdf["display_name"] = prefix + gdf["district_name_th"]
    return gdf.sort_values("district_id").reset_index(drop=True)


@st.cache_data(show_spinner="กำลังโหลดสถิติความเสี่ยง...")
def load_trends() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, dtype={"district_id": str})


@st.cache_data(show_spinner=False)
def load_geometries() -> dict[str, dict]:
    gdf = load_districts()
    features = json.loads(gdf[["district_id", "geometry"]].to_json())["features"]
    return {f["properties"]["district_id"]: f["geometry"] for f in features}


def add_custom_score(trends: pd.DataFrame, weights: dict[str, int]) -> pd.DataFrame:
    """คะแนนถ่วงน้ำหนัก 0–100 ถ้าน้ำหนักเป็นศูนย์ทั้งหมดจะใช้น้ำหนักเท่ากัน"""
    values = pd.Series(weights, dtype=float)
    if values.sum() == 0:
        values[:] = 1.0
    values /= values.sum()
    scored = trends.copy()
    scored["custom_risk_score"] = scored[values.index].dot(values).clip(0, 100).round(2)
    return scored


def format_value(value: float, column: str) -> str:
    _, unit, decimals = RAW_METRICS[column]
    return f"{value:,.{decimals}f} {unit}"


def cluster_badge(row: pd.Series) -> None:
    st.badge(row["risk_cluster_th"], color=CLUSTER_COLORS[int(row["risk_cluster_id"])])


def sidebar(districts: gpd.GeoDataFrame, trends: pd.DataFrame):
    with st.sidebar:
        st.header("ตัวกรองข้อมูล")
        provinces = (
            districts[["province_id", "province_name_th"]]
            .drop_duplicates()
            .sort_values("province_id")["province_name_th"]
            .tolist()
        )
        province = st.selectbox("เลือกจังหวัด", [ALL_PROVINCES, *provinces])

        year = st.slider(
            "เลือกปีที่ต้องการดูข้อมูล (ค.ศ.)",
            int(trends["year"].min()), int(trends["year"].max()), 2025,
        )
        if (trends.loc[trends["year"] == year, "data_type"] == "forecast").all():
            st.badge("ค่าพยากรณ์แนวโน้ม", color="orange")
        else:
            st.badge("ข้อมูลสถิติย้อนหลัง", color="blue")
        st.caption(f"ปี พ.ศ. {year + 543}")

        st.header("ปรับน้ำหนักความกังวลของผู้ซื้อบ้าน")
        st.caption("เลือกระดับความกังวลต่อความเสี่ยงแต่ละด้านในการอยู่อาศัยระยะยาว")
        weights = {
            column: CONCERN_LEVELS[st.radio(
                label,
                list(CONCERN_LEVELS),
                index=list(CONCERN_LEVELS).index(DEFAULT_CONCERN),
                horizontal=True,
                key=f"weight_{column}",
            )]
            for column, (label, _) in FACTORS.items()
        }
        total = sum(weights.values())
        if total == 0:
            st.info("ท่านเลือก \"ไม่กังวล\" ทุกปัจจัย ระบบจึงใช้น้ำหนักเท่ากันทุกปัจจัย")
            shares = {column: 1 / len(weights) for column in weights}
        else:
            shares = {column: weight / total for column, weight in weights.items()}
        with st.container(border=True, key="card_weights"):
            st.markdown("**สัดส่วนที่ใช้คำนวณคะแนน**")
            st.markdown("\n".join(f"- {FACTORS[c][0]}: {share:.0%}" for c, share in shares.items()))
    return province, year, weights


def build_map(view: pd.DataFrame, geometries: dict[str, dict]) -> folium.Map:
    colormap = LinearColormap(
        MAP_COLORS, vmin=0, vmax=100,
        caption="คะแนนความเสี่ยงตามน้ำหนักของคุณ (0 = ต่ำ, 100 = สูง)",
    )
    features = [
        {
            "type": "Feature",
            "geometry": geometries[row.district_id],
            "properties": {
                "district_id": row.district_id,
                "display_name": row.display_name,
                "province_name_th": row.province_name_th,
                "custom_risk_score": round(float(row.custom_risk_score), 1),
                "risk_cluster_th": row.risk_cluster_th,
            },
        }
        for row in view.itertuples(index=False)
    ]
    # ใช้ OpenStreetMap ที่ปรับเป็นสีเทาอ่อนเพื่อให้สีระดับความเสี่ยงเด่นชัด
    # (แผนที่ฐาน CartoDB positron ต้องใช้ API key จึงแสดงลายน้ำทับทั้งแผนที่)
    fmap = folium.Map(tiles=None, control_scale=True)
    folium.TileLayer("OpenStreetMap", class_name="muted-tiles", control=False).add_to(fmap)
    fmap.get_root().header.add_child(folium.Element(
        "<style>.muted-tiles{filter:grayscale(1) brightness(1.08) opacity(0.65)}</style>"
    ))
    folium.GeoJson(
        {"type": "FeatureCollection", "features": features},
        style_function=lambda f: {
            "fillColor": colormap(f["properties"]["custom_risk_score"]),
            "color": "#555555",
            "weight": 0.8,
            "fillOpacity": 0.78,
        },
        highlight_function=lambda _: {"weight": 3, "color": "#222222", "fillOpacity": 0.9},
        tooltip=folium.GeoJsonTooltip(
            fields=["display_name", "province_name_th", "custom_risk_score", "risk_cluster_th"],
            aliases=["พื้นที่:", "จังหวัด:", "คะแนนความเสี่ยง:", "กลุ่มความเสี่ยง:"],
        ),
    ).add_to(fmap)
    colormap.add_to(fmap)

    bounds = gpd.GeoSeries.from_wkt(view["geometry_wkt"]).total_bounds
    fmap.fit_bounds([[bounds[1], bounds[0]], [bounds[3], bounds[2]]])
    return fmap


def selection_layer(geometry: dict) -> folium.FeatureGroup:
    """เส้นขอบเน้นเขตที่เลือก วาดแยกชั้นเพื่อไม่ให้แผนที่โหลดใหม่เมื่อเปลี่ยนเขต"""
    group = folium.FeatureGroup(name="selected")
    folium.GeoJson(
        {"type": "Feature", "geometry": geometry, "properties": {}},
        style_function=lambda _: {"color": "#1D4ED8", "weight": 4, "fillOpacity": 0},
        interactive=False,
    ).add_to(group)
    return group


def on_map_click() -> None:
    state = st.session_state.get("risk_map") or {}
    drawing = state.get("last_active_drawing") or {}
    district_id = (drawing.get("properties") or {}).get("district_id")
    if district_id:
        st.session_state["district_id"] = district_id


def radar_chart(rows: list[tuple[str, pd.Series]]) -> go.Figure:
    labels = [short for _, short in FACTORS.values()]
    fig = go.Figure()
    for (name, row), color in zip(rows, cycle(CHART_COLORS)):
        values = [row[column] for column in FACTORS]
        fig.add_trace(go.Scatterpolar(
            r=values + values[:1], theta=labels + labels[:1], name=name,
            # เมื่อเปรียบเทียบหลายพื้นที่จะแสดงเฉพาะเส้น เพื่อไม่ให้สีซ้อนทับกันจนอ่านยาก
            fill="toself" if len(rows) <= 3 else "none",
            opacity=0.7 if len(rows) <= 3 else 1.0,
            line={"color": color},
            hovertemplate="%{theta}: %{r:.1f} คะแนน",
        ))
    fig.update_layout(
        polar={"radialaxis": {"range": [0, 100], "tickvals": [20, 40, 60, 80, 100]}},
        showlegend=len(rows) > 1,
        legend={"orientation": "h", "y": -0.12},
        height=420 if len(rows) > 1 else 380,
        margin={"l": 60, "r": 60, "t": 30, "b": 30},
        paper_bgcolor=TRANSPARENT,
        font={"family": CHART_FONT},
    )
    fig.update_polars(bgcolor=TRANSPARENT)
    return fig


def score_donut_chart(score: float, label: str) -> go.Figure:
    """วงแหวนคะแนน 0–100 แสดงตัวเลขกลางวง"""
    fig = go.Figure(go.Pie(
        values=[score, 100 - score], hole=0.74, sort=False, direction="clockwise",
        marker={"colors": [PRIMARY, TRACK_COLOR]}, textinfo="none", hoverinfo="skip",
    ))
    fig.add_annotation(
        text=(f"<span style='font-size:28px'><b>{score:.1f}</b></span><br>"
              f"<span style='font-size:12px;color:#64748B'>{label}</span>"),
        x=0.5, y=0.5, showarrow=False,
    )
    fig.update_layout(
        showlegend=False, height=170, margin={"l": 0, "r": 0, "t": 5, "b": 5},
        paper_bgcolor=TRANSPARENT, font={"family": CHART_FONT, "color": "#0F172A"},
    )
    return fig


def trend_chart(
    series: list[tuple[str, pd.DataFrame]], column: str, axis_title: str, year: int
) -> go.Figure:
    fig = go.Figure()
    single = len(series) == 1
    for (name, data), color in zip(series, cycle(CHART_COLORS)):
        data = data.sort_values("year")
        historical = data[data["year"] < FIRST_FORECAST_YEAR]
        # เริ่มเส้นพยากรณ์จากปี 2025 เพื่อให้เส้นต่อเนื่องกัน
        forecast = data[data["year"] >= FIRST_FORECAST_YEAR - 1]
        area = {"fill": "tozeroy", "fillcolor": "rgba(37, 99, 235, 0.10)"} if single else {}
        for part, label, dash in ((historical, "สถิติย้อนหลัง", "solid"), (forecast, "พยากรณ์", "dash")):
            fig.add_trace(go.Scatter(
                x=part["year"], y=part[column],
                name=label if single else name,
                legendgroup=None if single else name,
                showlegend=single or dash == "solid",
                mode="lines+markers",
                line={"color": color, "dash": dash, "width": 3 if single else 2,
                      "shape": "spline", "smoothing": 0.6},
                hovertemplate="ปี %{x}: %{y:,.2f}",
                **area,
            ))
    fig.add_vline(
        x=year, line={"color": "#94A3B8", "dash": "dot"},
        annotation_text=f"ปีที่เลือก {year}", annotation_position="top left",
    )
    fig.update_layout(
        xaxis={"title": "ปี (ค.ศ.)", "dtick": 2, "showgrid": False},
        yaxis={"title": axis_title, "gridcolor": GRID_COLOR, "zeroline": False},
        paper_bgcolor=TRANSPARENT,
        plot_bgcolor=TRANSPARENT,
        font={"family": CHART_FONT},
        legend={"orientation": "h", "y": -0.25},
        height=380 if single else 420,
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
    )
    if single:
        # พื้นที่ใต้กราฟจะดึงแกนลงถึง 0 ค่าที่อยู่ห่างจาก 0 มาก (เช่น อุณหภูมิ) จะดูเป็นเส้นราบ
        values = series[0][1][column]
        low, high = float(values.min()), float(values.max())
        if low > 0.5 * high:
            pad = (high - low) * 0.25 or high * 0.05
            fig.update_yaxes(range=[low - pad, high + pad])
    return fig


def trend_choices() -> dict[str, str]:
    return {
        "custom_risk_score": "คะแนนความเสี่ยงตามน้ำหนักของคุณ",
        "overall_risk_score": "คะแนนความเสี่ยงรวม (น้ำหนักเท่ากัน)",
        **{c: f"คะแนน{label}" for c, (label, _) in FACTORS.items()},
        **{c: f"{label} ({unit})" for c, (label, unit, _) in RAW_METRICS.items()},
    }


def homebuyer_advice(row: pd.Series) -> None:
    """คำแนะนำของปัจจัยที่คะแนนสูงสุด 3 อันดับ แสดงเรียงกันในแนวนอน"""
    focus = sorted(FACTORS, key=lambda c: row[c], reverse=True)[:3]
    st.subheader(f"คำแนะนำสำหรับการเลือกซื้อหรือสร้างบ้าน: {row['display_name']}")
    if row[focus[0]] < MEDIUM_SCORE:
        st.success(
            f"ทุกปัจจัยมีคะแนนต่ำกว่า {MEDIUM_SCORE} ความเสี่ยงโดยเปรียบเทียบไม่สูง "
            "คำแนะนำด้านล่างเป็นการป้องกันเบื้องต้น"
        )

    for slot, column in zip(st.columns(len(focus), gap="medium"), focus):
        score = row[column]
        if score >= HIGH_SCORE:
            level, color = "ควรให้ความสำคัญมาก", "red"
        elif score >= MEDIUM_SCORE:
            level, color = "ควรระวัง", "orange"
        else:
            level, color = "ความเสี่ยงต่ำ", "green"
        with slot:
            st.markdown(f"**{FACTORS[column][0]}** ({score:.0f}/100)")
            st.badge(level, color=color)
            st.markdown("\n".join(f"- {tip}" for tip in ADVICE[column]))
    st.caption(
        "คำแนะนำนี้เป็นแนวทางเบื้องต้นจากค่าเฉลี่ยระดับเขต/อำเภอ ไม่ใช่การประเมินรายแปลง "
        "ควรสำรวจพื้นที่จริงและปรึกษาวิศวกรหรือสถาปนิกก่อนซื้อหรือก่อสร้าง"
    )


def district_panel(history: pd.DataFrame, row: pd.Series, year: int) -> None:
    st.subheader(row["display_name"])
    st.caption(f"จังหวัด{row['province_name_th']}" if row["province_id"] != BANGKOK_ID
               else row["province_name_th"])

    previous = history.loc[history["year"] == year - 1, "custom_risk_score"]
    delta = None
    if not previous.empty:
        delta = f"{row['custom_risk_score'] - previous.iloc[0]:+.1f} จากปี {year - 1}"
    donut, metric = st.columns([2, 3], vertical_alignment="center")
    with donut:
        st.plotly_chart(
            score_donut_chart(float(row["custom_risk_score"]), "จาก 100"),
            config=PLOTLY_CONFIG, key="score_donut",
        )
    with metric:
        st.metric(
            f"คะแนนปี {year}",
            f"{row['custom_risk_score']:.1f} / 100",
            delta, delta_color="inverse", border=True,
            help="คะแนนความเสี่ยงตามน้ำหนักของคุณ (ยิ่งต่ำยิ่งดี)",
        )
        cluster_badge(row)
    st.caption("กลุ่มความเสี่ยงมาจากแบบจำลองจัดกลุ่ม 5 ปัจจัย ไม่เปลี่ยนตามน้ำหนักที่ปรับ")

    st.markdown("#### ค่าที่วัดได้จริง")
    columns = st.columns(2)
    for index, (column, (label, unit, _)) in enumerate(RAW_METRICS.items()):
        columns[index % 2].metric(
            f"{label} ({unit})", format_value(row[column], column).removesuffix(f" {unit}"),
            border=True,
        )

    st.markdown("#### คะแนนความเสี่ยง 5 ด้าน")
    st.plotly_chart(radar_chart([(row["display_name"], row)]), config=PLOTLY_CONFIG)

    st.markdown("#### แนวโน้ม 15 ปี (2016–2030)")
    choices = trend_choices()
    column = st.selectbox(
        "เลือกตัวชี้วัด", list(choices), format_func=choices.get, key="trend_metric"
    )
    st.plotly_chart(
        trend_chart([(row["display_name"], history)], column, choices[column], year),
        config=PLOTLY_CONFIG,
    )
    st.caption(
        "อัตราทรุดตัว: สถานี GNSS ปรับเทียบเฉพาะเขต/อำเภอที่มีผลศึกษา จากดาวเทียม InSAR "
        "และหมุดระดับของกรมแผนที่ทหาร/กรมทรัพยากรน้ำบาดาล (ช่วงปี 2006–2021)"
    )
    st.caption(
        "ความสูงพื้นดิน: Copernicus DEM (อ้างอิงยีออยด์ EGM2008) "
        "ยังไม่ได้ปรับแก้ด้วยแบบจำลองยีออยด์ของประเทศไทย (กรมแผนที่ทหาร, 2560) ค่าจึงเป็นค่าประมาณ"
    )


def safest_first(view: pd.DataFrame) -> pd.DataFrame:
    """เรียงจากคะแนนต่ำไปสูง ถ้าคะแนนเท่ากันเรียงตามรหัสเขต"""
    return view.sort_values(["custom_risk_score", "district_id"])


def select_district(district_id: str) -> None:
    st.session_state["district_id"] = district_id
    st.session_state["scroll_to_detail"] = True


def scroll_to_detail() -> None:
    """เลื่อนหน้าจอไปที่แผงรายละเอียดเขต"""
    # เลขรอบทำให้ HTML ไม่ซ้ำเดิม สคริปต์จึงทำงานใหม่แม้กดปุ่มเดิมติดกัน
    count = st.session_state.get("scroll_count", 0) + 1
    st.session_state["scroll_count"] = count
    components.html(
        f"""<script>
        // รอบที่ {count}
        setTimeout(() => {{
            const panel = window.parent.document.querySelector(".st-key-card_panel");
            if (panel) panel.scrollIntoView({{ behavior: "smooth", block: "start" }});
        }}, 300);
        </script>""",
        height=0,
    )


def safe_card(rank: int, row, outlook_score: float, outlook_year: int) -> str:
    background, color = RANK_COLORS[rank - 1]
    pill_background, pill_color = CLUSTER_PILLS[int(row.risk_cluster_id)]
    return (
        '<div class="safe-card">'
        f'<span class="rank-badge" style="background:{background};color:{color}">{rank:02d}</span>'
        f'<div class="safe-name">{escape(row.display_name)}</div>'
        f'<div class="safe-muted">{escape(row.province_name_th)}</div>'
        f'<div class="safe-score">{row.custom_risk_score:.1f}</div>'
        f'<span class="cluster-pill" style="background:{pill_background};color:{pill_color}">'
        f'{escape(row.risk_cluster_th)}</span>'
        f'<div class="safe-muted">คาดการณ์ปี {outlook_year}: {outlook_score:.1f}</div>'
        '</div>'
    )


def top_safest(
    ranked: pd.DataFrame, outlook: pd.Series, outlook_year: int, province: str, year: int,
    district_id: str,
) -> None:
    top = ranked.head(TOP_N)
    with st.container(border=True, key="card_safest"):
        st.subheader("5 อันดับพื้นที่ปลอดภัยที่สุด")
        area = "กรุงเทพฯ และปริมณฑล" if province == ALL_PROVINCES else province
        st.caption(
            f"สำหรับการเลือกที่อยู่อาศัยระยะยาว: {area} ปี {year} "
            "จัดอันดับตามคะแนนความเสี่ยงตามน้ำหนักของคุณ (ยิ่งต่ำยิ่งดี)"
        )
        slots = st.columns(TOP_N)
        for rank, (slot, row) in enumerate(zip(slots, top.itertuples(index=False)), start=1):
            active = row.district_id == district_id
            card_key = "card_safe_active" if active else f"card_safe_{row.district_id}"
            with slot, st.container(border=True, key=card_key, height="stretch"):
                st.markdown(
                    safe_card(rank, row, outlook[row.district_id], outlook_year),
                    unsafe_allow_html=True,
                )
                st.button(
                    "กำลังแสดงข้อมูล" if active else "ดูรายละเอียด",
                    key=f"safe_btn_{row.district_id}",
                    type="primary" if active else "secondary",
                    on_click=select_district, args=(row.district_id,),
                    use_container_width=True,
                )
        if len(ranked) < TOP_N:
            st.caption(f"พื้นที่ที่เลือกมีเพียง {len(ranked)} เขต/อำเภอ จึงแสดงทั้งหมด")


def top_riskiest(ranked: pd.DataFrame) -> None:
    with st.expander("5 อันดับพื้นที่ความเสี่ยงสูงสุด"):
        top = ranked.sort_values(
            ["custom_risk_score", "district_id"], ascending=[False, True]
        ).head(TOP_N)[["display_name", "province_name_th", "custom_risk_score", "risk_cluster_th"]]
        top.columns = ["เขต/อำเภอ", "จังหวัด", "คะแนน", "กลุ่มความเสี่ยง"]
        top.insert(0, "อันดับ", range(1, len(top) + 1))
        st.dataframe(
            top, hide_index=True, use_container_width=True,
            column_config={"คะแนน": st.column_config.NumberColumn(format="%.1f")},
        )


def map_tab(
    scored: pd.DataFrame, current: pd.DataFrame, province: str, year: int,
) -> None:
    view = current if province == ALL_PROVINCES else current[current["province_name_th"] == province]
    ranked = safest_first(view)
    options = view.sort_values(["province_id", "display_name"])["district_id"].tolist()
    names = view.set_index("district_id")["display_name"].to_dict()
    provinces = view.set_index("district_id")["province_name_th"].to_dict()

    # กำหนดค่าใหม่ทุกรอบ เพื่อคงเขตที่เลือกไว้แม้รายการตัวเลือกเปลี่ยน
    # ถ้ายังไม่มีเขตที่เลือกได้ ให้ใช้พื้นที่ปลอดภัยอันดับ 1
    selected = st.session_state.get("district_id")
    district_id = selected if selected in options else ranked["district_id"].iloc[0]
    st.session_state["district_id"] = district_id
    row = view[view["district_id"] == district_id].iloc[0]

    last_year = int(scored["year"].max())
    outlook = scored[scored["year"] == last_year].set_index("district_id")["custom_risk_score"]

    top_safest(ranked, outlook, last_year, province, year, district_id)
    top_riskiest(ranked)
    with st.container(border=True, key="card_advice"):
        homebuyer_advice(row)

    left, right = st.columns([3, 2], gap="medium")
    with left, st.container(border=True, key="card_map"):
        st.selectbox(
            "เลือกเขต/อำเภอ (หรือคลิกบนแผนที่)", options,
            format_func=lambda i: f"{names[i]} ({provinces[i]})", key="district_id",
        )
        geometries = load_geometries()
        st_folium(
            build_map(view, geometries),
            key="risk_map",
            height=650,
            use_container_width=True,
            returned_objects=["last_active_drawing", "last_object_clicked"],
            feature_group_to_add=selection_layer(geometries[district_id]),
            on_change=on_map_click,
        )

    with right, st.container(border=True, key="card_panel"):
        district_panel(scored[scored["district_id"] == district_id], row, year)

    # ค่านี้ถูกตั้งเฉพาะตอนกดปุ่มบนการ์ด การเปลี่ยนตัวกรองหรือรายการเลือกจึงไม่เลื่อนหน้าจอ
    if st.session_state.pop("scroll_to_detail", False):
        st.toast(f"กำลังแสดงรายละเอียด: {row['display_name']}", icon="📍")
        scroll_to_detail()


def compare_tab(scored: pd.DataFrame, current: pd.DataFrame, year: int) -> None:
    options = current.sort_values(["province_id", "display_name"])["district_id"].tolist()
    indexed = current.set_index("district_id")

    def label(district_id: str) -> str:
        return f"{indexed.at[district_id, 'display_name']} ({indexed.at[district_id, 'province_name_th']})"

    # ตั้งค่าเริ่มต้นครั้งเดียว เพื่อไม่ให้รายการที่ผู้ใช้เลือกถูกรีเซ็ตเมื่อปรับปีหรือน้ำหนัก
    if "compare_ids" not in st.session_state:
        st.session_state["compare_ids"] = safest_first(current)["district_id"].head(2).tolist()

    st.caption(f"เลือกได้จากทุก {len(options)} เขต/อำเภอ โดยไม่ขึ้นกับตัวกรองจังหวัด")
    ids = st.multiselect(
        "เลือกพื้นที่ที่ต้องการเปรียบเทียบ (ตั้งแต่ 2 พื้นที่ขึ้นไป)",
        options, format_func=label, key="compare_ids",
        placeholder="พิมพ์ชื่อเขต/อำเภอ",
    )
    if len(ids) < 2:
        st.info("กรุณาเลือกอย่างน้อย 2 พื้นที่เพื่อเปรียบเทียบ")
        return

    rows = [indexed.loc[i] for i in ids]
    names = [row["display_name"] for row in rows]

    for start in range(0, len(ids), CARDS_PER_ROW):
        chunk = rows[start:start + CARDS_PER_ROW]
        for slot, row in zip(st.columns(CARDS_PER_ROW), chunk):
            with slot, st.container(border=True, key=f"card_compare_{row.name}"):
                st.markdown(f"**{row['display_name']}**")
                st.metric(f"คะแนนปี {year}", f"{row['custom_risk_score']:.1f} / 100")
                cluster_badge(row)

    radar_column, trend_column = st.columns(2, gap="medium")
    with radar_column, st.container(border=True, key="card_radar"):
        st.markdown(f"#### คะแนน 5 ด้าน ปี {year}")
        st.plotly_chart(radar_chart(list(zip(names, rows))), config=PLOTLY_CONFIG, key="compare_radar")
    with trend_column, st.container(border=True, key="card_trend"):
        st.markdown("#### แนวโน้ม 15 ปี (2016–2030)")
        choices = trend_choices()
        column = st.selectbox(
            "เลือกตัวชี้วัด", list(choices), format_func=choices.get, key="compare_metric"
        )
        st.caption("เส้นทึบคือสถิติย้อนหลัง เส้นประคือค่าพยากรณ์")
        series = [(name, scored[scored["district_id"] == i]) for name, i in zip(names, ids)]
        st.plotly_chart(
            trend_chart(series, column, choices[column], year),
            config=PLOTLY_CONFIG, key="compare_trend",
        )

    with st.container(border=True, key="card_table"):
        st.markdown(f"#### ค่าที่วัดได้จริง ปี {year}")
        table = [
            {
                "ตัวชี้วัด": f"{title} ({unit})",
                **{name: format_value(row[c], c).removesuffix(f" {unit}") for name, row in zip(names, rows)},
            }
            for c, (title, unit, _) in RAW_METRICS.items()
        ]
        st.dataframe(pd.DataFrame(table), hide_index=True, use_container_width=True)


def methodology() -> None:
    with st.expander(
        "แหล่งที่มาของข้อมูลและระเบียบวิธีวิเคราะห์ (Data Sources & Methodology)", expanded=False
    ):
        st.markdown("""
#### ชุดข้อมูลตั้งต้น

| ปัจจัย | แหล่งข้อมูล | ข้อจำกัดในการตีความ |
|---|---|---|
| น้ำท่วม | ขอบเขตน้ำท่วมช่วงฤดูฝนจากภาพเรดาร์ Sentinel-1 SAR | ตรวจจับน้ำท่วมในเขตเมืองหนาแน่นได้จำกัด และอาจรวมนาข้าวที่มีน้ำขัง |
| แผ่นดินทรุดและพื้นที่ต่ำ | แบบจำลองความสูง Copernicus DEM (GLO-30) ความเร็วการเคลื่อนตัวแนวดิ่งจากสถานี GNSS โดย Nevada Geodetic Laboratory (UNR NGL) ปรับเทียบด้วยผลศึกษา InSAR และหมุดระดับ (กรมแผนที่ทหาร กรมทรัพยากรน้ำบาดาล และบทความประชุมวิศวกรรมโยธาแห่งชาติ) | ใช้อัตราค่าเดียวกับทุกปีย้อนหลัง ปรับเทียบได้ 27 จาก 79 เขต/อำเภอ โดยผลศึกษาเก่าหรือหยาบมีน้ำหนักน้อยกว่า และ DEM รวมความสูงของอาคารและเรือนยอดไม้ |
| ความร้อนสะสม | อุณหภูมิพื้นผิวกลางวันเฉลี่ยรายปีจาก MODIS Land Surface Temperature (MOD11A2) | เป็นอุณหภูมิพื้นผิว ไม่ใช่อุณหภูมิอากาศ |
| โรงงานอุตสาหกรรม | ทะเบียนโรงงานจำพวกที่ 2 และ 3 ของกรมโรงงานอุตสาหกรรม | แสดงได้ระดับเขต/อำเภอ ไม่รวมโรงงานในนิคมอุตสาหกรรมและโรงงานที่เลิกกิจการแล้ว |
| ฝุ่น PM 2.5 | ค่าเฉลี่ยรายปีจากสถานีตรวจวัดของกรมควบคุมมลพิษ (PCD) และ OpenAQ (เฉพาะส่วนที่ PCD ไม่ได้เผยแพร่) | จำนวนสถานีในแต่ละปีไม่เท่ากัน |

#### กระบวนการวิเคราะห์

1. **การประมาณค่าเชิงพื้นที่ (IDW Interpolation)** ประมาณอัตราการทรุดตัวและค่า PM 2.5 จากสถานีใกล้เคียงด้วยวิธีถ่วงน้ำหนักผกผันกับระยะทางยกกำลังสอง แล้วปรับอัตราทรุดตัวเข้าหาค่าจากผลศึกษา (100% สำหรับค่าที่วัดในช่วงปี 2016–2025, 50% สำหรับค่าที่วัดก่อนหน้านั้น, 25% สำหรับการจัดชั้นการทรุดตัวสะสมปี 2006–2010)
2. **การสรุปค่ารายพื้นที่ (Zonal Statistics)** สรุปค่าความสูง อุณหภูมิพื้นผิว สัดส่วนพื้นที่น้ำท่วม และจำนวนโรงงาน ครบทั้ง 79 เขต/อำเภอ
3. **การแปลงเป็นคะแนน** ปรับค่าแต่ละปัจจัยเป็นคะแนน 0–100 ด้วยวิธี Min-Max โดยอ้างอิงช่วงค่าของข้อมูลปี 2016–2025
4. **การพยากรณ์แนวโน้มปี 2026–2030** ใช้แนวโน้มเชิงเส้นแบบลดทอน (Damped Linear Trend) ที่ประมาณจากข้อมูลปี 2016–2025
5. **การจัดกลุ่มความเสี่ยง (K-Means)** แบ่งเป็น 4 กลุ่มจากคะแนนทั้ง 5 ด้านของข้อมูลย้อนหลัง

ค่าพยากรณ์เป็นการต่อแนวโน้มจากอดีต ไม่ใช่การรับรองเหตุการณ์ในอนาคต
""")


def main() -> None:
    st.set_page_config(
        page_title="แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล",
        layout="wide",
    )
    # ธีม SaaS และซ่อนเมนูของ Streamlit ซึ่งเป็นภาษาอังกฤษ
    st.markdown(APP_CSS, unsafe_allow_html=True)
    st.title("แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล")
    st.caption("ช่วยผู้ซื้อบ้านเปรียบเทียบความเสี่ยงราย เขต/อำเภอ ปี 2016–2030")
    if IS_MOCK_DATA:
        st.warning(
            "**ข้อมูลจำลองเพื่อการสาธิต** ค่าความเสี่ยงทั้งหมดเป็นข้อมูลสังเคราะห์ "
            "ห้ามใช้ประกอบการตัดสินใจซื้อหรือสร้างบ้านจริง"
        )

    missing = [p for p in (GEOJSON_PATH, CSV_PATH) if not p.exists()]
    if missing:
        st.error("ไม่พบไฟล์ข้อมูล: " + ", ".join(p.relative_to(ROOT).as_posix() for p in missing))
        st.stop()

    districts = load_districts()
    trends = load_trends()
    province, year, weights = sidebar(districts, trends)
    scored = add_custom_score(trends, weights)

    attributes = pd.DataFrame(districts.drop(columns="geometry"))
    attributes["geometry_wkt"] = districts.geometry.envelope.to_wkt()
    current = attributes.merge(
        scored[scored["year"] == year], on="district_id", how="inner", validate="one_to_one"
    )

    first, second = st.tabs(["แผนที่วิเคราะห์ความเสี่ยงรายเขต", "เปรียบเทียบหลายพื้นที่"])
    with first:
        map_tab(scored, current, province, year)
    with second:
        compare_tab(scored, current, year)

    methodology()


main()
