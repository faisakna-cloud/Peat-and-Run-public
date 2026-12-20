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
    for expected in ("/", "/map.html", "/waqf.html", "/api/health", "/api/latest-date", "/api/data-range", "/api/geojson", "/api/tmat", "/api/pfvi", "/api/simulate-grid"):
        assert expected in routes


def test_landing_and_map_routes():
    from fastapi.testclient import TestClient
    from api.index import app

    client = TestClient(app)
    res_home = client.get("/")
    assert res_home.status_code == 200
    assert "PeatGuard" in res_home.text
    assert "Protect Before the Flames." in res_home.text
    assert "peatguardShine" in res_home.text
    assert "Eric Hehl" not in res_home.text
    assert "Pulang Pisau Peat Hydrological Unit" in res_home.text
    assert "How Our Idea Works" in res_home.text
    assert "P-B_kSnBH1E" in res_home.text
    assert "PARTNERS &amp; COLLABORATORS" in res_home.text
    assert "partnerMarqueeScroll" in res_home.text
    assert "assets/logos/08-ipb-university.png" in res_home.text
    assert "map.html" in res_home.text
    assert client.get("/assets/logos/08-ipb-university.png").status_code == 200
    assert "Badan Informasi Geospasial" in res_home.text
    assert "Diktisaintek Berdampak" not in res_home.text
    assert "Monitoring Grids" not in res_home.text
    assert "IPB University" in res_home.text

    res_map = client.get("/map.html")
    assert res_map.status_code == 200
    assert "leaflet" in res_map.text.lower()
    assert 'href="/"' in res_map.text
    assert "openWaqfSimulator" in res_map.text
    assert "toggleMapFeaturesMenu" in res_map.text
    assert "toggleBasemapMenu" in res_map.text
    assert "switchHydrologyTab" in res_map.text
    assert "syncSimParamsFromGrid" in res_map.text
    assert "renderActualChart" in res_map.text
    assert "10 Lokasi Prioritas" in res_map.text
    assert "renderTopPriorityLocations" in res_map.text
    assert "focusPriorityGrid" in res_map.text
    assert "toggleContourMode" not in res_map.text
    assert "toggleRoadsOverlay" not in res_map.text

    res_sim = client.post(
        "/api/simulate-grid",
        json={"grid_id": "113.55_-2.80", "start_date": "2019-05-01", "end_date": "2019-05-05"},
    )
    assert res_sim.status_code == 200
    sim_json = res_sim.json()
    if sim_json.get("series"):
        assert "pfvi" in sim_json["series"][0]
        assert "baseline_tmat" in sim_json["series"][0]

    res_waqf = client.get("/waqf.html")
    assert res_waqf.status_code == 200
    assert "Productive Cash Waqf" in res_waqf.text
    assert "W = P" in res_waqf.text
    assert "G = max(0, C" in res_waqf.text
    assert "md:grid-cols-3" in res_waqf.text
    assert "print-summary-only" in res_waqf.text
    assert "@page" in res_waqf.text
    assert "printSummarySheet" in res_waqf.text

    res_range = client.get("/api/data-range")
    assert res_range.status_code == 200
    assert "latest_date" in res_range.json()

    assert "favicon.png" in res_home.text
    assert "favicon.png" in res_map.text
    assert "favicon.png" in res_waqf.text
    assert client.get("/favicon.ico").status_code == 200
    assert client.get("/favicon.png").status_code == 200
    assert client.get("/assets/favicon.png").status_code == 200

    res_hero = client.get("/assets/hero-peatland.jpg")
    assert res_hero.status_code == 200

    res_team = client.get("/assets/team/rifki.png")
    assert res_team.status_code == 200
