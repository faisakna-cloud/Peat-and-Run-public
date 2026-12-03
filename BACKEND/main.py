import os
import sys
import json
import math
import csv
import tempfile
from pathlib import Path
from datetime import date as Date, timedelta
from functools import lru_cache
from urllib.request import urlopen
from threading import Lock

import duckdb
import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / '.env')
DATA_DIR = BASE_DIR / 'DATA'
FRONTEND_DIR = BASE_DIR / 'FRONTEND'
STORAGE_URL = os.getenv('PEATGUARD_STORAGE_URL', 'https://lmlbrtgiikoycnsnjulj.supabase.co/storage/v1/object/public/Peatguard').rstrip('/')
CACHE_DIR = Path(tempfile.gettempdir()) / 'peatguard_historical_v1'
CACHE_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_LOCK = Lock()
PEAT_PARAMS = {
    'DB': {'Sy': .483, 'WF_below': .1, 'WF_above': 10.0},
    'DF': {'Sy': .309, 'WF_below': .653, 'WF_above': 100.0},
    'UF': {'Sy': .362, 'WF_below': .1, 'WF_above': 10.0},
}
app = FastAPI(title='RAWAT GAMBUT / PeatGuard API')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'], allow_headers=['*'])


def valid_date(value):
    try:
        d = Date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, 'Tanggal harus YYYY-MM-DD')
    if not 2001 <= d.year <= 2025:
        raise HTTPException(422, 'Arsip tersedia untuk 2001–2025')
    return d


def parquet_file(year):
    path = CACHE_DIR / f'peatguard_{year}.parquet'
    with DOWNLOAD_LOCK:
        if not path.exists():
            tmp = path.with_suffix('.part')
            try:
                with urlopen(f'{STORAGE_URL}/{path.name}', timeout=30) as response:
                    tmp.write_bytes(response.read())
                with duckdb.connect() as con:
                    con.execute('SELECT * FROM read_parquet(?) LIMIT 0', [str(tmp)])
                tmp.replace(path)
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                print('Parquet download:', type(exc).__name__)
                raise HTTPException(502, 'Arsip historis tidak dapat dibaca') from exc
    return str(path)


def number(v):
    if v is None:
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def mean(values, digits):
    values = [v for v in values if v is not None]
    return round(sum(values)/len(values), digits) if values else None


@lru_cache(maxsize=1)
def grid_geojson():
    try:
        with psycopg.connect(os.environ['SUPABASE_DATABASE_URL'], sslmode='require', connect_timeout=15) as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT grid_id, kelas_gambut, ST_AsGeoJSON(geom) FROM public.grid_reference ORDER BY grid_id')
                rows = cur.fetchall()
        return {'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'properties': {'grid_id': str(gid), 'kelas_gambut': klass},
             'geometry': json.loads(geom) if geom else None} for gid, klass, geom in rows]}
    except Exception as exc:
        print('PostGIS:', type(exc).__name__)
        raise HTTPException(502, 'Grid Supabase tidak dapat dibaca') from exc


def local_classes():
    path = DATA_DIR / 'Grid_Gambut_Pulang_Pisau.geojson'
    if not path.exists():
        return {}
    geojson = json.loads(path.read_text(encoding='utf-8'))
    return {str(feature['properties'].get('grid_id')): feature['properties'].get('kelas_gambut')
            for feature in geojson.get('features', [])}


def classes():
    try:
        return {f['properties']['grid_id']: f['properties']['kelas_gambut'] for f in grid_geojson()['features']}
    except Exception:
        return local_classes()


class GridSimulationRequest(BaseModel):
    grid_id: str
    start_date: Date
    end_date: Date
    specific_yield: float = Field(gt=0)


TMAT_LOCAL = DATA_DIR / 'TMAT_Harian_Pulang_Pisau_2001_2019.parquet'


def read_tmat(year=None):
    if year:
        return parquet_file(year)
    raise HTTPException(502, 'Data TMAT tidak tersedia')


@app.get('/api/health')
def health():
    return {'status': 'ok', 'storage': STORAGE_URL}


@app.get('/api/geojson')
def api_geojson():
    try:
        return grid_geojson()
    except HTTPException:
        local = DATA_DIR / 'Grid_Gambut_Pulang_Pisau.geojson'
        if local.exists():
            return json.loads(local.read_text(encoding='utf-8'))
        raise


@app.get('/api/boundary')
def api_boundary():
    path = DATA_DIR / 'Pulang_Pisau_Boundary.geojson'
    if not path.exists():
        raise HTTPException(404, 'Data batas kabupaten tidak tersedia')
    return json.loads(path.read_text(encoding='utf-8'))


@app.get('/api/roads')
def api_roads():
    path = DATA_DIR / 'Pulang_Pisau_Roads.geojson'
    if not path.exists():
        raise HTTPException(404, 'Data jalan tidak tersedia')
    return json.loads(path.read_text(encoding='utf-8'))


def tmat_fallback():
    path = DATA_DIR / 'TMAT_Pulang_Pisau_2001_2019.geojson'
    if not path.exists():
        return []
    geojson = json.loads(path.read_text(encoding='utf-8'))
    return [
        {'grid_id': feature['properties']['grid_id'],
         'tmat': number(feature['properties'].get('TMAT_mean')),
         'ch': 0.0,
         'eto': number(feature['properties'].get('TMAT_mean')),
         'kelas_gambut': feature['properties'].get('kelas_gambut')}
        for feature in geojson.get('features', [])
    ]


@app.get('/api/tmat')
def api_tmat(date: str):
    target = valid_date(date)
    try:
        path = read_tmat(target.year)
        grid_classes = local_classes()
        with duckdb.connect() as con:
            rows = con.execute(
                'SELECT grid_id, rainfall_rnl_mm, et0_mm, wtd_m '
                'FROM read_parquet(?) WHERE CAST(obs_date AS DATE) = ? ORDER BY grid_id',
                [path, target.isoformat()],
            ).fetchall()
        data = [
            {'grid_id': gid, 'tmat': number(wtd), 'ch': number(ch), 'eto': number(eto),
             'kelas_gambut': grid_classes.get(str(gid))}
            for gid, ch, eto, wtd in rows
        ]
    except Exception:
        data = tmat_fallback()
    vulnerable = sum(1 for row in data if row['tmat'] is not None and row['tmat'] <= -0.40)
    return {'date': target.isoformat(), 'data': data, 'summary': {'vulnerable_grids': vulnerable}}


@app.get('/api/pfvi')
def api_pfvi(date: str):
    target = valid_date(date)
    if target.year <= 2019:
        monthly_path = DATA_DIR / 'Website_JSON' / f'PFVI_{target.year}_{target.month:02d}.json'
        if monthly_path.exists():
            monthly = json.loads(monthly_path.read_text(encoding='utf-8'))
            values = monthly.get(target.isoformat())
            if values is not None:
                data = [{'grid_id': gid, 'pfvi': number(value)} for gid, value in values.items()]
                return {'date': target.isoformat(), 'data': data,
                        'summary': {'vulnerable_grids': sum(1 for row in data if row['pfvi'] is not None and row['pfvi'] >= 70)},
                        'status': 'available'}

        parquet_path = DATA_DIR / 'PFVI_Harian_Pulang_Pisau_2001_2019.parquet'
        if parquet_path.exists():
            with duckdb.connect() as con:
                rows = con.execute(
                    'SELECT grid_id, PFVI FROM read_parquet(?) '
                    'WHERE CAST(tanggal AS DATE) = ? ORDER BY grid_id',
                    [str(parquet_path), target.isoformat()],
                ).fetchall()
            data = [{'grid_id': gid, 'pfvi': number(pfvi)} for gid, pfvi in rows]
            if data:
                return {'date': target.isoformat(), 'data': data,
                        'summary': {'vulnerable_grids': sum(1 for row in data if row['pfvi'] is not None and row['pfvi'] >= 70)},
                        'status': 'available'}

    return {'date': target.isoformat(), 'data': [],
            'summary': {'vulnerable_grids': 0}, 'status': 'not_available'}


@app.get('/api/tmat/timeseries')
def api_tmat_timeseries(grid_id: str, start_date: str, end_date: str):
    start = valid_date(start_date)
    end = valid_date(end_date)
    rows = []
    with duckdb.connect() as con:
        for year in range(start.year, end.year + 1):
            path = read_tmat(year)
            year_start = max(start, Date(year, 1, 1))
            year_end = min(end, Date(year, 12, 31))
            year_rows = con.execute(
            'SELECT CAST(obs_date AS DATE), wtd_m, rainfall_rnl_mm, et0_mm '
            'FROM read_parquet(?) WHERE grid_id = ? AND obs_date BETWEEN ? AND ? ORDER BY obs_date',
            [path, grid_id, year_start.isoformat(), year_end.isoformat()],
            ).fetchall()
            rows.extend(year_rows)
    return {'grid_id': grid_id, 'series': [
        {'tanggal': str(tanggal), 'tmat': number(wtd), 'ch': number(ch), 'eto': number(eto)}
        for tanggal, wtd, ch, eto in rows
    ]}


@app.post('/api/simulate-grid')
def api_simulate_grid(request: GridSimulationRequest):
    path = read_tmat(request.start_date.year)
    grid_classes = local_classes()
    previous_date = request.start_date - timedelta(days=1)
    initial_wtd = -0.5
    with duckdb.connect() as con:
        previous = con.execute(
            'SELECT wtd_m FROM read_parquet(?) WHERE grid_id = ? AND obs_date <= ? ORDER BY obs_date DESC LIMIT 1',
            [path, request.grid_id, previous_date.isoformat()],
        ).fetchone()
        if previous and previous[0] is not None:
            initial_wtd = number(previous[0])
        rows = con.execute(
            'SELECT CAST(obs_date AS DATE), rainfall_rnl_mm, et0_mm, wtd_m '
            'FROM read_parquet(?) WHERE grid_id = ? AND obs_date BETWEEN ? AND ? ORDER BY obs_date',
            [path, request.grid_id, request.start_date.isoformat(), request.end_date.isoformat()],
        ).fetchall()
    if not rows:
        raise HTTPException(404, 'Grid atau rentang tanggal tidak ditemukan')

    klass = grid_classes.get(str(request.grid_id)) or 'DF'
    params = PEAT_PARAMS.get(klass, PEAT_PARAMS['DF'])
    wf_below = params['WF_below']
    wf_above = params['WF_above']

    from model.tmat_model import simulate_daily
    import pandas as pd
    data = pd.DataFrame({
        'date': [row[0] for row in rows],
        'rain_mm': [row[1] for row in rows],
        'ET0': [row[2] for row in rows],
    })
    simulated = simulate_daily(data, {
        'Sy': request.specific_yield,
        'WF_below': wf_below,
        'WF_above': wf_above,
    }, wtd_awal=initial_wtd)

    series = []
    for baseline_row, (_, simulated_row) in zip(rows, simulated.iterrows()):
        series.append({
            'tanggal': str(baseline_row[0]),
            'baseline_tmat': number(baseline_row[3]),
            'simulated_tmat': number(simulated_row['tmat_m']),
        })
    return {'grid_id': request.grid_id, 'kelas_gambut': klass, 'series': series}