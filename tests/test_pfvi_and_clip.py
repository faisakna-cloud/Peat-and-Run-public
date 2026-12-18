import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from model.pfvi_model import classify_pfvi, simulate_pfvi


def test_pfvi_simulation_and_bounds():
    df = pd.DataFrame({
        "date": ["2026-12-01", "2026-12-02", "2026-12-03"],
        "rain_mm": [0.0, 2.0, 25.0],
        "Tmax": [33.0, 34.0, 30.0],
        "WTD": [-0.35, -0.37, -0.25],
    })
    out = simulate_pfvi(df, r0_mm=2650.0, pfvi_awal=60.0, prev_rain_mm=0.0)
    assert len(out) == 3
    assert out["PFVI"].between(0.0, 300.0).all()
    assert out.loc[0, "RF"] == 0.0
    assert out.loc[1, "RF"] == 0.0
    assert np.isclose(out.loc[2, "RF"], 19.9)


def test_pfvi_classification():
    assert classify_pfvi(50.0) == "Rendah"
    assert classify_pfvi(120.0) == "Sedang"
    assert classify_pfvi(200.0) == "Tinggi"
    assert classify_pfvi(260.0) == "Ekstrem"


def test_clipped_geojson_invariants():
    grid_path = Path("DATA/Grid_Gambut_Pulang_Pisau.geojson")
    if not grid_path.exists():
        pytest.skip("DATA/Grid_Gambut_Pulang_Pisau.geojson tidak tersedia")
    with open(grid_path, "r", encoding="utf-8") as f:
        fc = json.load(f)
    assert len(fc["features"]) == 251
    sample_props = fc["features"][0]["properties"]
    for key in ("grid_id", "kelas_gambut", "longitude", "latitude"):
        assert key in sample_props


def test_vercel_api_entrypoint_imports():
    from api.index import app
    routes = {r.path for r in app.routes}
    for expected in ("/", "/api/health", "/api/latest-date", "/api/geojson", "/api/tmat", "/api/pfvi", "/api/simulate-grid"):
        assert expected in routes
