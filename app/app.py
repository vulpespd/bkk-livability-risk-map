"""แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล (docs/SCHEMA.md v1.0.0)

รันจากโฟลเดอร์หลักของโปรเจกต์:  streamlit run app/app.py
"""

from __future__ import annotations

import json
from itertools import cycle
from pathlib import Path

import folium
import geopandas as gpd
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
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
    "#1c7ed6", "#d9480f", "#2b8a3e", "#7048e8", "#c2255c",
    "#0c8599", "#e67700", "#495057", "#5c3c10", "#364fc7",
]
TOP_N = 5
CARDS_PER_ROW = 4
# ระดับความกังวล -> น้ำหนัก
CONCERN_LEVELS = {"ไม่กังวล": 0, "น้อย": 1, "ปานกลาง": 2, "มาก": 3}
DEFAULT_CONCERN = "ปานกลาง"
PLOTLY_CONFIG = {"displayModeBar": False}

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
        "ลงเสาเข็มให้ถึงชั้นดินแข็งตามที่วิศวกรกำหนดจากผลเจาะสำรวจดิน ทั้งตัวบ้าน ส่วนต่อเติม และโรงจอดรถ",
        "เผื่อระดับถมดินและพื้นบ้านสำหรับการทรุดตัวระยะยาว พร้อมวางระบบระบายน้ำและปั๊มน้ำไม่ให้น้ำย้อนเข้าบ้าน",
        "บ้านมือสองควรตรวจรอยร้าว พื้นเอียง ท่อแตก และรอยแยกระหว่างตัวบ้านกับพื้นรอบบ้าน",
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
        with st.container(border=True):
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
        style_function=lambda _: {"color": "#0b3d91", "weight": 4, "fillOpacity": 0},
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
        for part, label, dash in ((historical, "สถิติย้อนหลัง", "solid"), (forecast, "พยากรณ์", "dash")):
            fig.add_trace(go.Scatter(
                x=part["year"], y=part[column],
                name=label if single else name,
                legendgroup=None if single else name,
                showlegend=single or dash == "solid",
                mode="lines+markers", line={"color": color, "dash": dash, "width": 3 if single else 2},
                hovertemplate="ปี %{x}: %{y:,.2f}",
            ))
    fig.add_vline(
        x=year, line={"color": "gray", "dash": "dot"},
        annotation_text=f"ปีที่เลือก {year}", annotation_position="top left",
    )
    fig.update_layout(
        xaxis={"title": "ปี (ค.ศ.)", "dtick": 2},
        yaxis={"title": axis_title},
        legend={"orientation": "h", "y": -0.25},
        height=380 if single else 420,
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
    )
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
    st.metric(
        f"คะแนนความเสี่ยงตามน้ำหนักของคุณ ปี {year}",
        f"{row['custom_risk_score']:.1f} / 100",
        delta, delta_color="inverse", border=True,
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


def safest_first(view: pd.DataFrame) -> pd.DataFrame:
    """เรียงจากคะแนนต่ำไปสูง ถ้าคะแนนเท่ากันเรียงตามรหัสเขต"""
    return view.sort_values(["custom_risk_score", "district_id"])


def top_safest(
    ranked: pd.DataFrame, outlook: pd.Series, outlook_year: int, province: str, year: int
) -> None:
    top = ranked.head(TOP_N)
    with st.container(border=True):
        st.subheader("5 อันดับพื้นที่ปลอดภัยที่สุด")
        area = "กรุงเทพฯ และปริมณฑล" if province == ALL_PROVINCES else province
        st.caption(
            f"สำหรับการเลือกที่อยู่อาศัยระยะยาว: {area} ปี {year} "
            "จัดอันดับตามคะแนนความเสี่ยงตามน้ำหนักของคุณ (ยิ่งต่ำยิ่งดี)"
        )
        slots = st.columns(TOP_N)
        for rank, (slot, row) in enumerate(zip(slots, top.itertuples(index=False)), start=1):
            with slot:
                st.markdown(f"**อันดับ {rank}**  \n{row.display_name}")
                st.caption(row.province_name_th)
                st.metric("คะแนน", f"{row.custom_risk_score:.1f}", label_visibility="collapsed")
                cluster_badge(pd.Series(row._asdict()))
                st.caption(f"คาดการณ์ปี {outlook_year}: {outlook[row.district_id]:.1f}")
        if len(ranked) < TOP_N:
            st.caption(f"พื้นที่ที่เลือกมีเพียง {len(ranked)} เขต/อำเภอ จึงแสดงทั้งหมด")


def top_riskiest(ranked: pd.DataFrame) -> None:
    with st.expander("5 อันดับพื้นที่ความเสี่ยงสูงสุด"):
        top = ranked.iloc[::-1].head(TOP_N)[
            ["display_name", "province_name_th", "custom_risk_score", "risk_cluster_th"]
        ]
        top.columns = ["เขต/อำเภอ", "จังหวัด", "คะแนน", "กลุ่มความเสี่ยง"]
        st.dataframe(
            top, hide_index=True,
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

    top_safest(ranked, outlook, last_year, province, year)
    top_riskiest(ranked)
    with st.container(border=True):
        homebuyer_advice(row)

    left, right = st.columns([3, 2], gap="medium")
    with left, st.container(border=True):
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

    with right, st.container(border=True):
        district_panel(scored[scored["district_id"] == district_id], row, year)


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
            with slot, st.container(border=True):
                st.markdown(f"**{row['display_name']}**")
                st.metric(f"คะแนนปี {year}", f"{row['custom_risk_score']:.1f} / 100")
                cluster_badge(row)

    radar_column, trend_column = st.columns(2, gap="medium")
    with radar_column, st.container(border=True):
        st.markdown(f"#### คะแนน 5 ด้าน ปี {year}")
        st.plotly_chart(radar_chart(list(zip(names, rows))), config=PLOTLY_CONFIG, key="compare_radar")
    with trend_column, st.container(border=True):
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

    with st.container(border=True):
        st.markdown(f"#### ค่าที่วัดได้จริง ปี {year}")
        table = [
            {
                "ตัวชี้วัด": f"{title} ({unit})",
                **{name: format_value(row[c], c).removesuffix(f" {unit}") for name, row in zip(names, rows)},
            }
            for c, (title, unit, _) in RAW_METRICS.items()
        ]
        st.dataframe(pd.DataFrame(table), hide_index=True)


def main() -> None:
    st.set_page_config(
        page_title="แผนที่ความเสี่ยงการอยู่อาศัย กรุงเทพฯ และปริมณฑล",
        layout="wide",
    )
    # ซ่อนเมนูของ Streamlit ซึ่งเป็นภาษาอังกฤษ และปรับระยะห่างของหน้า
    st.markdown(
        "<style>[data-testid='stToolbarActions'],[data-testid='stMainMenu'],"
        "[data-testid='stAppDeployButton']{display:none}"
        "[data-testid='stMainBlockContainer']{padding-top:3rem}"
        "[data-testid='stMainBlockContainer'] h1{font-size:2rem}"
        # ให้ตัวเลือกทั้ง 4 ระดับในแถบด้านข้างอยู่ในบรรทัดเดียว
        "[data-testid='stSidebar'] [role='radiogroup']{column-gap:0}</style>",
        unsafe_allow_html=True,
    )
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


main()
