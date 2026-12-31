import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

app = FastAPI(title="RAWAT GAMBUT / PeatGuard API - Hydrological, PFVI & Waqf Engine")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DATA_DIR = BASE_DIR / "DATA"
FRONTEND_DIR = BASE_DIR / "FRONTEND"
INDEX_HTML_PATH = FRONTEND_DIR / "index.html"
MAP_HTML_PATH = FRONTEND_DIR / "map.html"
WAQF_HTML_PATH = FRONTEND_DIR / "waqf.html"
TMAT_PARQUET = (DATA_DIR / "TMAT_Harian_Pulang_Pisau_2001_2019.parquet").as_posix()
PFVI_PARQUET = (DATA_DIR / "PFVI_Harian_Pulang_Pisau_2001_2019.parquet").as_posix()
REALTIME_PARQUET = (DATA_DIR / "Realtime_TMAT_PFVI.parquet").as_posix()
PFVI_JSON_DIR = DATA_DIR / "Website_JSON"
GEOJSON_PATH = DATA_DIR / "Grid_Gambut_Pulang_Pisau.geojson"
BOUNDARY_PATH = DATA_DIR / "Pulang_Pisau_Boundary.geojson"
ROADS_PATH = DATA_DIR / "Pulang_Pisau_Roads.geojson"

# Parameter teroptimasi dari Riset (Hooijer & Vernimmen 2026)
PEAT_PARAMS = {
    "DB": {"Sy": 0.483, "WF_below": 0.1, "WF_above": 10.0},
    "DF": {"Sy": 0.309, "WF_below": 0.653, "WF_above": 100.0},
    "UF": {"Sy": 0.362, "WF_below": 0.1, "WF_above": 10.0},
}

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = (
    os.environ.get("SUPABASE_KEY", "").strip()
    or os.environ.get("SUPABASE_ANON_KEY", "").strip()
    or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
)
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)

_http_client: httpx.Client | None = None
_duck_con: Any = None
_grid_cache: dict[str, Any] = {}
_spatial_cache: dict[str, dict] = {}


def _get_http() -> httpx.Client:
    global _http_client
    if _http_client is None:
        _http_client = httpx.Client(
            timeout=20.0,
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
            },
        )
    return _http_client


def _get_duck():
    global _duck_con
    if _duck_con is None:
        import duckdb
        _duck_con = duckdb.connect()
    return _duck_con


def _load_supabase_grids() -> tuple[dict[int, dict], dict[str, dict]]:
    if "idx_map" in _grid_cache and "id_map" in _grid_cache:
        return _grid_cache["idx_map"], _grid_cache["id_map"]

    res = _get_http().get(
        f"{SUPABASE_URL}/rest/v1/peat_grids?select=idx,grid_id,kelas_gambut,longitude,latitude&limit=1000"
    )
    res.raise_for_status()
    rows = res.json()
    idx_map = {int(r["idx"]): r for r in rows}
    id_map = {str(r["grid_id"]): r for r in rows}
    if idx_map:
        _grid_cache["idx_map"] = idx_map
        _grid_cache["id_map"] = id_map
    return idx_map, id_map


def _load_spatial_layer(layer_key: str, local_path: Path) -> dict:
    if layer_key in _spatial_cache:
        return _spatial_cache[layer_key]

    if USE_SUPABASE:
        try:
            res = _get_http().get(
                f"{SUPABASE_URL}/rest/v1/peat_spatial_layers",
                params={"layer_key": f"eq.{layer_key}", "select": "geojson", "limit": "1"},
            )
            if res.status_code == 200:
                rows = res.json()
                if rows and rows[0].get("geojson"):
                    _spatial_cache[layer_key] = rows[0]["geojson"]
                    return _spatial_cache[layer_key]
        except Exception as exc:
            print(f"Warning Supabase spatial layer ({layer_key}):", exc)

    if local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            _spatial_cache[layer_key] = data
            return data
    return {"type": "FeatureCollection", "features": []}


class SimulationRequest(BaseModel):
    grid_id: str
    start_date: str = "2019-05-01"
    end_date: str = "2019-05-31"
    specific_yield: float | None = None
    initial_tmat: float | None = None
    wf_multiplier: float = 1.0


class SyncRequest(BaseModel):
    start_date: str | None = None
    end_date: str | None = None


@app.get("/")
def read_root():
    if INDEX_HTML_PATH.exists():
        return FileResponse(INDEX_HTML_PATH)
    return {"message": "RAWAT GAMBUT API running. FRONTEND/index.html not found."}


@app.get("/index.html")
def read_index():
    if INDEX_HTML_PATH.exists():
        return FileResponse(INDEX_HTML_PATH)
    return {"message": "FRONTEND/index.html not found."}


@app.get("/map.html")
@app.get("/map")
def read_map():
    if MAP_HTML_PATH.exists():
        return FileResponse(MAP_HTML_PATH)
    return {"message": "FRONTEND/map.html not found."}


@app.get("/waqf.html")
@app.get("/waqf")
def read_waqf():
    if WAQF_HTML_PATH.exists():
        return FileResponse(WAQF_HTML_PATH)
    return {"message": "FRONTEND/waqf.html not found."}


@app.get("/favicon.ico")
def read_favicon_ico():
    ico_path = FRONTEND_DIR / "assets" / "favicon.ico"
    if ico_path.exists():
        return FileResponse(ico_path, media_type="image/x-icon")
    return {"message": "favicon.ico not found."}


@app.get("/favicon.png")
def read_favicon_png():
    png_path = FRONTEND_DIR / "assets" / "favicon.png"
    if png_path.exists():
        return FileResponse(png_path, media_type="image/png")
    return {"message": "favicon.png not found."}


@app.get("/api/health")
def get_health():
    latest = get_latest_date()
    return {
        "status": "ok",
        "backend": "supabase" if USE_SUPABASE else "local_parquet",
        "latest_date": latest["latest_date"],
        "min_date": latest["min_date"],
    }


@app.get("/api/data-range")
def get_data_range():
    return get_latest_date()


@app.get("/api/latest-date")
def get_latest_date():
    default_latest = "2019-12-31"
    if USE_SUPABASE:
        try:
            res = _get_http().get(
                f"{SUPABASE_URL}/rest/v1/peat_daily",
                params={"select": "tanggal", "order": "tanggal.desc", "limit": "1"},
            )
            res.raise_for_status()
            rows = res.json()
            if rows and rows[0].get("tanggal"):
                return {"latest_date": rows[0]["tanggal"], "min_date": "2001-01-01", "backend": "supabase"}
        except Exception as exc:
            print("Error Supabase latest-date:", exc)

    try:
        if os.path.exists(REALTIME_PARQUET):
            con = _get_duck()
            dt = con.execute(f"SELECT strftime(MAX(CAST(tanggal AS DATE)), '%Y-%m-%d') FROM '{REALTIME_PARQUET}'").fetchone()[0]
            if dt:
                return {"latest_date": dt, "min_date": "2001-01-01", "backend": "local_parquet"}
        if os.path.exists(TMAT_PARQUET):
            con = _get_duck()
            dt = con.execute(f"SELECT strftime(MAX(tanggal), '%Y-%m-%d') FROM '{TMAT_PARQUET}'").fetchone()[0]
            if dt:
                return {"latest_date": dt, "min_date": "2001-01-01", "backend": "local_parquet"}
    except Exception as exc:
        print("Error DuckDB latest-date:", exc)

    return {"latest_date": default_latest, "min_date": "2001-01-01", "backend": "fallback"}


@app.get("/api/geojson")
def get_geojson():
    return _load_spatial_layer("geojson", GEOJSON_PATH)


@app.get("/api/boundary")
def get_boundary():
    return _load_spatial_layer("boundary", BOUNDARY_PATH)


@app.get("/api/roads")
def get_roads():
    return _load_spatial_layer("roads", ROADS_PATH)


@app.get("/api/tmat")
def get_tmat_by_date(date: str = Query("2019-05-10")):
    meta = {
        "name": "Tinggi Muka Air Tanah (TMAT)",
        "unit": "meter (m)",
        "resolution": "0.05° × 0.05° (~5 km)",
        "source": "Historis 2001–2019 (CHIRPS v3, CHIRTS-ERA5) & Near Real-Time (dynamical.org CHIRPS v3 / IMERG Late + Open-Meteo ERA5-Land)",
    }

    if USE_SUPABASE:
        try:
            idx_map, _ = _load_supabase_grids()
            res = _get_http().get(
                f"{SUPABASE_URL}/rest/v1/peat_daily",
                params={
                    "tanggal": f"eq.{date}",
                    "select": "grid_idx,wtd,ch,et0,et_wf,source",
                    "limit": "1000",
                },
            )
            res.raise_for_status()
            rows = res.json()
            records = []
            tmat_vals = []
            for r in rows:
                gmeta = idx_map.get(int(r["grid_idx"]))
                if not gmeta:
                    continue
                tmat_val = r.get("wtd")
                if tmat_val is not None:
                    tmat_vals.append(float(tmat_val))
                records.append({
                    "grid_id": gmeta["grid_id"],
                    "tmat": tmat_val,
                    "ch": r.get("ch"),
                    "eto": r.get("et0"),
                    "et_wf": r.get("et_wf"),
                    "kelas_gambut": gmeta.get("kelas_gambut"),
                    "source": r.get("source"),
                })

            avg_tmat = sum(tmat_vals) / len(tmat_vals) if tmat_vals else -0.35
            vulnerable_cnt = sum(1 for v in tmat_vals if v <= -0.40)
            return {
                "date": date,
                "metadata": meta,
                "summary": {"avg_tmat": round(avg_tmat, 3), "vulnerable_grids": vulnerable_cnt},
                "data": records,
            }
        except Exception as exc:
            print("Error Supabase TMAT:", exc)
            return {"date": date, "metadata": meta, "summary": {"avg_tmat": -0.35, "vulnerable_grids": 0}, "data": []}

    # Fallback DuckDB Parquet lokal (Historis <= 2019-12-31 + Realtime > 2019-12-31)
    try:
        con = _get_duck()
        if date > "2019-12-31":
            if not os.path.exists(REALTIME_PARQUET):
                return {"date": date, "metadata": meta, "summary": {"avg_tmat": -0.35, "vulnerable_grids": 0}, "data": []}
            query = f"""
                SELECT grid_id, WTD as tmat, CH as ch, ET0 as eto, ET_WF as et_wf, kelas_gambut, source
                FROM '{REALTIME_PARQUET}'
                WHERE strftime(CAST(tanggal AS DATE), '%Y-%m-%d') = ?
            """
        else:
            query = f"""
                SELECT grid_id, WTD as tmat, CH as ch, ET0 as eto, ET_WF as et_wf, kelas_gambut, 'historical' as source
                FROM '{TMAT_PARQUET}'
                WHERE strftime(tanggal, '%Y-%m-%d') = ?
            """
        df = con.execute(query, [date]).df()
        avg_tmat = float(df["tmat"].mean()) if not df.empty and df["tmat"].notnull().any() else -0.35
        vulnerable_cnt = int((df["tmat"] <= -0.40).sum()) if not df.empty else 0
        return {
            "date": date,
            "metadata": meta,
            "summary": {"avg_tmat": round(avg_tmat, 3), "vulnerable_grids": vulnerable_cnt},
            "data": df.to_dict(orient="records"),
        }
    except Exception as exc:
        print("Error DuckDB TMAT:", exc)
        return {"date": date, "metadata": meta, "summary": {"avg_tmat": -0.35, "vulnerable_grids": 0}, "data": []}


@app.get("/api/pfvi")
def get_pfvi_by_date(date: str = Query("2019-05-10")):
    meta = {
        "name": "Peat Fire Vulnerability Index (PFVI)",
        "unit": "Indeks (0 – 300)",
        "resolution": "0.05° × 0.05° (~5 km)",
        "source": "Taufik et al. (2022) / peatfr — Historis & Near Real-Time",
    }

    if USE_SUPABASE:
        try:
            idx_map, _ = _load_supabase_grids()
            res = _get_http().get(
                f"{SUPABASE_URL}/rest/v1/peat_daily",
                params={
                    "tanggal": f"eq.{date}",
                    "select": "grid_idx,pfvi,kelas_pfvi",
                    "limit": "1000",
                },
            )
            res.raise_for_status()
            rows = res.json()
            records = []
            vals = []
            for r in rows:
                gmeta = idx_map.get(int(r["grid_idx"]))
                if not gmeta:
                    continue
                pval = r.get("pfvi")
                if pval is not None:
                    vals.append(float(pval))
                records.append({
                    "grid_id": gmeta["grid_id"],
                    "pfvi": pval,
                    "kelas_PFVI": r.get("kelas_pfvi"),
                })
            avg_pfvi = sum(vals) / len(vals) if vals else 0.0
            high_risk_cnt = sum(1 for v in vals if v > 150)
            return {
                "date": date,
                "metadata": meta,
                "summary": {"avg_pfvi": round(avg_pfvi, 2), "high_risk_grids": high_risk_cnt},
                "data": records,
            }
        except Exception as exc:
            print("Error Supabase PFVI:", exc)
            return {"date": date, "metadata": meta, "summary": {"avg_pfvi": 0, "high_risk_grids": 0}, "data": []}

    # Lokal fallback: Website_JSON -> Realtime Parquet -> Historical Parquet
    yyyy_mm = date[:7].replace("-", "_")
    json_file = PFVI_JSON_DIR / f"PFVI_{yyyy_mm}.json"
    if date <= "2019-12-31" and json_file.exists():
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
            "summary": {"avg_pfvi": round(avg_pfvi, 2), "high_risk_grids": high_risk_cnt},
            "data": records,
        }

    try:
        con = _get_duck()
        if date > "2019-12-31":
            if not os.path.exists(REALTIME_PARQUET):
                return {"date": date, "metadata": meta, "summary": {"avg_pfvi": 0, "high_risk_grids": 0}, "data": []}
            query = f"""
                SELECT grid_id, PFVI as pfvi, kelas_PFVI
                FROM '{REALTIME_PARQUET}'
                WHERE strftime(CAST(tanggal AS DATE), '%Y-%m-%d') = ?
            """
        else:
            query = f"""
                SELECT grid_id, PFVI as pfvi, kelas_PFVI
                FROM '{PFVI_PARQUET}'
                WHERE strftime(tanggal, '%Y-%m-%d') = ?
            """
        df = con.execute(query, [date]).df()
        avg_pfvi = float(df["pfvi"].mean()) if not df.empty else 0.0
        high_risk_cnt = int((df["pfvi"] > 150).sum()) if not df.empty else 0
        return {
            "date": date,
            "metadata": meta,
            "summary": {"avg_pfvi": round(avg_pfvi, 2), "high_risk_grids": high_risk_cnt},
            "data": df.to_dict(orient="records"),
        }
    except Exception as exc:
        print("Error DuckDB PFVI:", exc)
        return {"date": date, "metadata": meta, "summary": {"avg_pfvi": 0, "high_risk_grids": 0}, "data": []}


def _fetch_grid_series_supabase(grid_id: str, start_date: str, end_date: str) -> tuple[str, list[dict]]:
    _, id_map = _load_supabase_grids()
    gmeta = id_map.get(grid_id)
    if not gmeta:
        return "DF", []
    grid_idx = int(gmeta["idx"])
    peat_class = str(gmeta.get("kelas_gambut") or "DF").strip()

    rows: list[dict] = []
    offset = 0
    page_size = 1000
    while True:
        res = _get_http().get(
            f"{SUPABASE_URL}/rest/v1/peat_daily",
            params=[
                ("grid_idx", f"eq.{grid_idx}"),
                ("tanggal", f"gte.{start_date}"),
                ("tanggal", f"lte.{end_date}"),
                ("select", "tanggal,ch,et0,wtd,et_wf,pfvi"),
                ("order", "tanggal.asc"),
                ("limit", str(page_size)),
                ("offset", str(offset)),
            ],
        )
        res.raise_for_status()
        batch = res.json()
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    series = [
        {
            "tanggal": r["tanggal"],
            "ch": float(r["ch"]),
            "eto": float(r["et0"]),
            "baseline_tmat": float(r["wtd"]),
            "et_wf": float(r["et_wf"]),
            "pfvi": float(r["pfvi"]) if r.get("pfvi") is not None else None,
        }
        for r in rows
    ]
    return peat_class, series


def _fetch_grid_series_local(grid_id: str, start_date: str, end_date: str) -> tuple[str, list[dict]]:
    con = _get_duck()
    frames = []
    if start_date <= "2019-12-31" and os.path.exists(TMAT_PARQUET):
        if os.path.exists(PFVI_PARQUET):
            q_hist = f"""
                SELECT strftime(t.tanggal, '%Y-%m-%d') as tanggal,
                       t.kelas_gambut,
                       t.CH as ch,
                       t.ET0 as eto,
                       t.WTD as baseline_tmat,
                       t.ET_WF as et_wf,
                       p.PFVI as pfvi
                FROM '{TMAT_PARQUET}' t
                LEFT JOIN '{PFVI_PARQUET}' p
                  ON t.grid_id = p.grid_id AND strftime(t.tanggal, '%Y-%m-%d') = strftime(p.tanggal, '%Y-%m-%d')
                WHERE t.grid_id = ?
                  AND strftime(t.tanggal, '%Y-%m-%d') BETWEEN ? AND ?
                ORDER BY t.tanggal ASC
            """
        else:
            q_hist = f"""
                SELECT strftime(tanggal, '%Y-%m-%d') as tanggal,
                       kelas_gambut,
                       CH as ch,
                       ET0 as eto,
                       WTD as baseline_tmat,
                       ET_WF as et_wf,
                       NULL as pfvi
                FROM '{TMAT_PARQUET}'
                WHERE grid_id = ?
                  AND strftime(tanggal, '%Y-%m-%d') BETWEEN ? AND ?
                ORDER BY tanggal ASC
            """
        df_h = con.execute(q_hist, [grid_id, start_date, min(end_date, "2019-12-31")]).df()
        if not df_h.empty:
            frames.append(df_h)

    if end_date > "2019-12-31" and os.path.exists(REALTIME_PARQUET):
        q_rt = f"""
            SELECT strftime(CAST(tanggal AS DATE), '%Y-%m-%d') as tanggal,
                   kelas_gambut,
                   CH as ch,
                   ET0 as eto,
                   WTD as baseline_tmat,
                   ET_WF as et_wf,
                   PFVI as pfvi
            FROM '{REALTIME_PARQUET}'
            WHERE grid_id = ?
              AND strftime(CAST(tanggal AS DATE), '%Y-%m-%d') BETWEEN ? AND ?
            ORDER BY tanggal ASC
        """
        df_r = con.execute(q_rt, [grid_id, max(start_date, "2020-01-01"), end_date]).df()
        if not df_r.empty:
            frames.append(df_r)

    if not frames:
        return "DF", []

    import pandas as pd
    df = pd.concat(frames, ignore_index=True).sort_values("tanggal")
    peat_class = str(df.iloc[0]["kelas_gambut"] or "DF").strip()
    series = df[["tanggal", "ch", "eto", "baseline_tmat", "et_wf", "pfvi"]].to_dict(orient="records")
    return peat_class, series


@app.post("/api/simulate-grid")
def simulate_single_grid(req: SimulationRequest):
    try:
        if USE_SUPABASE:
            peat_class, raw_series = _fetch_grid_series_supabase(req.grid_id, req.start_date, req.end_date)
        else:
            peat_class, raw_series = _fetch_grid_series_local(req.grid_id, req.start_date, req.end_date)

        if not raw_series:
            return {"grid_id": req.grid_id, "series": []}

        default_params = PEAT_PARAMS.get(peat_class, PEAT_PARAMS["DF"])
        sy = req.specific_yield if req.specific_yield is not None else default_params["Sy"]
        wtd_curr = req.initial_tmat if req.initial_tmat is not None else float(raw_series[0]["baseline_tmat"])

        out_series = []
        for idx, row in enumerate(raw_series):
            if idx == 0:
                sim_val = round(wtd_curr, 4)
            else:
                pt = float(row["ch"])
                et = float(row["eto"])
                et_wf_base = float(row["et_wf"])
                wf_base = max(0.0, et_wf_base - et)
                wf_sim = wf_base * req.wf_multiplier
                delta_wtd = (1.0 / max(0.05, sy)) * ((pt - (et + wf_sim)) / 1000.0)
                wtd_curr = min(0.20, max(-2.0, wtd_curr + delta_wtd))
                sim_val = round(wtd_curr, 4)

            pfvi_raw = row.get("pfvi")
            pfvi_val = round(float(pfvi_raw), 2) if pfvi_raw is not None and pfvi_raw == pfvi_raw else None

            out_series.append({
                "tanggal": row["tanggal"],
                "ch": float(row["ch"]),
                "eto": float(row["eto"]),
                "baseline_tmat": float(row["baseline_tmat"]),
                "simulated_tmat": sim_val,
                "pfvi": pfvi_val,
            })

        return {
            "grid_id": req.grid_id,
            "kelas_gambut": peat_class,
            "default_params": default_params,
            "applied_sy": sy,
            "series": out_series,
        }
    except Exception as exc:
        print("Error Simulasi Grid:", exc)
        return {"grid_id": req.grid_id, "series": []}


@app.post("/api/sync-dynamical")
def sync_dynamical_endpoint(req: SyncRequest | None = None):
    """Memicu sinkronisasi data dynamical.org (berjalan di environment penuh/lokal)."""
    try:
        from scripts.sync_dynamical import run_sync
    except ImportError as exc:
        return {
            "status": "unavailable_in_serverless",
            "message": "Dependensi pipeline (xarray/icechunk) tidak dibundel di runtime ringan Vercel. Jalankan scripts/sync_dynamical.py melalui GitHub Actions atau CLI lokal.",
            "detail": str(exc),
        }

    req_obj = req or SyncRequest()
    return run_sync(start_date=req_obj.start_date, end_date=req_obj.end_date)


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
    assets_dir = FRONTEND_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
    js_dir = FRONTEND_DIR / "js"
    if js_dir.exists():
        app.mount("/js", StaticFiles(directory=str(js_dir)), name="js")

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    app_module = "main:app" if os.path.exists("main.py") else "BACKEND.main:app"
    uvicorn.run(app_module, host="0.0.0.0", port=port, reload=True)
