import os
import sys
import json
import duckdb
import pandas as pd
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

app = FastAPI(title="RAWAT GAMBUT / PeatGuard API - Hydrological, PFVI & Waqf Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DATA_DIR = os.path.join(BASE_DIR, "DATA")
FRONTEND_DIR = os.path.join(BASE_DIR, "FRONTEND")
INDEX_HTML_PATH = os.path.join(FRONTEND_DIR, "index.html")
TMAT_PARQUET = os.path.join(DATA_DIR, "TMAT_Harian_Pulang_Pisau_2001_2019.parquet").replace("\\", "/")
PFVI_PARQUET = os.path.join(DATA_DIR, "PFVI_Harian_Pulang_Pisau_2001_2019.parquet").replace("\\", "/")
PFVI_JSON_DIR = os.path.join(DATA_DIR, "Website_JSON")
GEOJSON_PATH = os.path.join(DATA_DIR, "Grid_Gambut_Pulang_Pisau.geojson")
BOUNDARY_PATH = os.path.join(DATA_DIR, "Pulang_Pisau_Boundary.geojson")
ROADS_PATH = os.path.join(DATA_DIR, "Pulang_Pisau_Roads.geojson")

# Parameter teroptimasi dari Tabel 2 Riset (Hooijer & Vernimmen 2026)
PEAT_PARAMS = {
    "DB": {"Sy": 0.483, "WF_below": 0.1, "WF_above": 10.0},
    "DF": {"Sy": 0.309, "WF_below": 0.653, "WF_above": 100.0},
    "UF": {"Sy": 0.362, "WF_below": 0.1, "WF_above": 10.0},
}

con = duckdb.connect()

class SimulationRequest(BaseModel):
    grid_id: str
    start_date: str = "2019-05-01"
    end_date: str = "2019-05-31"
    specific_yield: float | None = None
    initial_tmat: float | None = None
    wf_multiplier: float = 1.0

@app.get("/")
def read_root():
    if os.path.exists(INDEX_HTML_PATH):
        return FileResponse(INDEX_HTML_PATH)
    return {"message": "RAWAT GAMBUT API running. FRONTEND/index.html not found."}

@app.get("/index.html")
def read_index():
    if os.path.exists(INDEX_HTML_PATH):
        return FileResponse(INDEX_HTML_PATH)
    return {"message": "FRONTEND/index.html not found."}

@app.get("/api/geojson")
def get_geojson():
    if os.path.exists(GEOJSON_PATH):
        with open(GEOJSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"type": "FeatureCollection", "features": []}

@app.get("/api/boundary")
def get_boundary():
    if os.path.exists(BOUNDARY_PATH):
        with open(BOUNDARY_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"type": "FeatureCollection", "features": []}

@app.get("/api/roads")
def get_roads():
    if os.path.exists(ROADS_PATH):
        with open(ROADS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"type": "FeatureCollection", "features": []}

@app.get("/api/tmat")
def get_tmat_by_date(date: str = "2019-05-10"):
    query = f"""
        SELECT grid_id, WTD as tmat, CH as ch, ET0 as eto, ET_WF as et_wf, kelas_gambut
        FROM '{TMAT_PARQUET}'
        WHERE strftime(tanggal, '%Y-%m-%d') = '{date}'
    """
    try:
        df = con.execute(query).df()
        avg_tmat = float(df['tmat'].mean()) if not df.empty and df['tmat'].notnull().any() else -0.35
        vulnerable_cnt = int((df['tmat'] <= -0.40).sum()) if not df.empty else 0

        return {
            "date": date,
            "metadata": {
                "name": "Tinggi Muka Air Tanah (TMAT) Historis",
                "unit": "meter (m)",
                "resolution": "0.05° × 0.05° (~5 km)",
                "source": "Simulasi Historis 2001–2019 (CHIRPS v3, CHIRTS-ERA5, Hooijer & Vernimmen 2026)"
            },
            "summary": {
                "avg_tmat": round(avg_tmat, 3),
                "vulnerable_grids": vulnerable_cnt
            },
            "data": df.to_dict(orient="records")
        }
    except Exception as e:
        print("Error DuckDB TMAT:", e)
        return {"date": date, "summary": {"avg_tmat": -0.35, "vulnerable_grids": 0}, "data": []}

@app.get("/api/pfvi")
def get_pfvi_by_date(date: str = "2019-05-10"):
    yyyy_mm = date[:7].replace("-", "_")
    json_file = os.path.join(PFVI_JSON_DIR, f"PFVI_{yyyy_mm}.json")

    meta = {
        "name": "Peat Fire Vulnerability Index (PFVI)",
        "unit": "Indeks (0 – 300)",
        "resolution": "0.05° × 0.05° (~5 km)",
        "source": "Simulasi Historis 2001–2019 (Taufik et al. 2022)"
    }

    if os.path.exists(json_file):
        with open(json_file, "r", encoding="utf-8") as f:
            monthly_data = json.load(f)
        day_dict = monthly_data.get(date, {})
        records = [{"grid_id": gid, "pfvi": val} for gid, val in day_dict.items()]
        vals = [v for v in day_dict.values() if v is not None]
        avg_pfvi = sum(vals) / len(vals) if vals else 0.0
        high_risk_cnt = sum(1 for v in vals if v > 150)
        return {
            "date": date,
            "metadata": meta,
            "summary": {
                "avg_pfvi": round(avg_pfvi, 2),
                "high_risk_grids": high_risk_cnt
            },
            "data": records
        }

    query = f"""
        SELECT grid_id, PFVI as pfvi, kelas_PFVI
        FROM '{PFVI_PARQUET}'
        WHERE strftime(tanggal, '%Y-%m-%d') = '{date}'
    """
    try:
        df = con.execute(query).df()
        avg_pfvi = float(df['pfvi'].mean()) if not df.empty else 0.0
        high_risk_cnt = int((df['pfvi'] > 150).sum()) if not df.empty else 0
        return {
            "date": date,
            "metadata": meta,
            "summary": {"avg_pfvi": round(avg_pfvi, 2), "high_risk_grids": high_risk_cnt},
            "data": df.to_dict(orient="records")
        }
    except Exception as e:
        print("Error PFVI:", e)
        return {"date": date, "metadata": meta, "summary": {"avg_pfvi": 0, "high_risk_grids": 0}, "data": []}

@app.post("/api/simulate-grid")
def simulate_single_grid(req: SimulationRequest):
    query = f"""
        SELECT strftime(tanggal, '%Y-%m-%d') as tanggal,
               kelas_gambut,
               CH as ch,
               ET0 as eto,
               WTD as baseline_tmat,
               ET_WF as et_wf
        FROM '{TMAT_PARQUET}'
        WHERE grid_id = '{req.grid_id}'
          AND strftime(tanggal, '%Y-%m-%d') BETWEEN '{req.start_date}' AND '{req.end_date}'
        ORDER BY tanggal ASC
    """
    try:
        df = con.execute(query).df()
        if df.empty:
            return {"grid_id": req.grid_id, "series": []}

        peat_class = str(df.iloc[0]['kelas_gambut']).strip()
        default_params = PEAT_PARAMS.get(peat_class, PEAT_PARAMS["DF"])

        sy = req.specific_yield if req.specific_yield is not None else default_params["Sy"]
        wtd_curr = req.initial_tmat if req.initial_tmat is not None else float(df.iloc[0]['baseline_tmat'])

        simulated_series = []
        for idx, row in df.iterrows():
            if idx == 0:
                simulated_series.append(round(wtd_curr, 4))
            else:
                pt = float(row['ch'])
                et = float(row['eto'])
                et_wf_base = float(row['et_wf'])
                wf_base = max(0.0, et_wf_base - et)
                wf_sim = wf_base * req.wf_multiplier

                delta_wtd = (1.0 / max(0.05, sy)) * ((pt - (et + wf_sim)) / 1000.0)
                wtd_curr = min(0.20, max(-2.0, wtd_curr + delta_wtd))
                simulated_series.append(round(wtd_curr, 4))

        df['simulated_tmat'] = simulated_series
        return {
            "grid_id": req.grid_id,
            "kelas_gambut": peat_class,
            "default_params": default_params,
            "applied_sy": sy,
            "series": df[['tanggal', 'ch', 'eto', 'baseline_tmat', 'simulated_tmat']].to_dict(orient="records")
        }
    except Exception as e:
        print("Error Simulasi Grid:", e)
        return {"grid_id": req.grid_id, "series": []}

# Mount static files jika folder FRONTEND ada
if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
    js_dir = os.path.join(FRONTEND_DIR, "js")
    if os.path.exists(js_dir):
        app.mount("/js", StaticFiles(directory=js_dir), name="js")

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    app_module = "main:app" if os.path.exists("main.py") else "BACKEND.main:app"
    uvicorn.run(app_module, host="0.0.0.0", port=port, reload=True)
