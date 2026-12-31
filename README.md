# PeatGuard — Peatland Hydrology GDSS & Cash Waqf Financing Pathway

**Protect Before the Flames.**

PeatGuard (built by **Team Peat and Run**, IPB University — Indonesia) is a full-stack **Geospatial Decision Support System (GDSS)** for daily peatland groundwater level (**TMAT / WTD**) and **Peat Fire Vulnerability Index (PFVI)** monitoring across **251 monitoring grids** in **Pulang Pisau Regency, Central Kalimantan**, paired with a **Productive Cash Waqf Financing Pathway** simulator.

- **Live Web App (Vercel + Supabase):** https://peat-and-run-public.vercel.app/
- **Interactive Spatial Map:** https://peat-and-run-public.vercel.app/map.html
- **Cash Waqf Pathway & Simulator:** https://peat-and-run-public.vercel.app/waqf.html

---

## Core Architecture

```
dynamical.org (CHIRPS v3 + IMERG Late Icechunk Zarr) & Open-Meteo (ERA5-Land)
        │  [GitHub Actions daily cron @ 02:00 UTC / scripts/sync_dynamical.py]
        ▼
  Hydrology & Fire Engines (Python)
   ├─ model/tmat_model.py   (model_tmat_v5 daily water balance)
   └─ model/pfvi_model.py   (Taufik et al. 2022 / peatfr PFVI 0–300)
        │
        ▼
  Supabase PostgreSQL (peat_grids, peat_daily, peat_spatial_layers)
  [or Local DuckDB + Parquet fallback in DATA/]
        │
        ▼
  FastAPI Backend (BACKEND/main.py + api/index.py on Vercel)
        │
        ▼
  Frontend Web App (FRONTEND/)
   ├─ index.html  (Landing Page, Methodology & Walkthrough Video, Partners Marquee, Team)
   ├─ map.html    (Leaflet Spatial Map, Top 10 Priority Locations, 1-Grid Actual/Scenario Chart)
   └─ waqf.html   (4-Stage Cash Waqf Pathway, 4-Step Financing Simulator, A4 Print Report)
```

---

## Web Application Pages & Features

1. **Landing Page ([`FRONTEND/index.html`](FRONTEND/index.html) — `/`)**
   - Hero section featuring the PeatGuard shield identity, tagline (*Protect Before the Flames.*), and direct CTAs to the spatial map and architecture walkthrough.
   - **How PeatGuard Works**: Overview of the TMAT v5 Hydrology Engine, PFVI Early Warning (`-0.40 m` critical threshold), and Waqf Financing Pathway.
   - **Methodology & Walkthrough**: Pipeline overview paired with an embedded walkthrough video (*How Our Idea Works*).
   - **Partners & Collaborators**: Pure-CSS infinite marquee ribbon showcasing partner logos stored in `FRONTEND/assets/logos/`.
   - **Team Section**: Team Peat and Run (Rifki, Ivana, Akna, Ranthy — IPB University, ASEAN Geospatial Challenge 2027).

2. **Spatial Map Dashboard ([`FRONTEND/map.html`](FRONTEND/map.html) — `/map.html`, `/map`)**
   - Interactive Leaflet map over 251 peatland polygons clipped to the official Pulang Pisau administrative boundary (`scripts/clip_grid.py`).
   - **Collapsible Controls**: Top *Map Layers* bar (`TMAT`, `PFVI`, `Pulang Pisau Boundary`, `Critical Risk Filter`, date picker from `2001-01-01` to latest synced date) and bottom-left *Basemap* switcher (`OpenStreetMap`, `Google Satellite`, `Google Maps`, `Dark Mode`).
   - **Top-Left Overview Card**: Grid search, selected grid TMAT/PFVI/Rainfall/`ET₀` metrics, direct navigation back to Home (`/`), and `Waqf Scheme` shortcut passing the selected `?grid=...&date=...`.
   - **1-Grid Hydrology Monitor (Right Drawer)**:
     - **Actual Data Tab (Default)**: Automatically opens when a grid is clicked, plotting daily observed/synced `TMAT (m)` and `PFVI (0–300)` from Supabase/API alongside the `-0.40 m` critical threshold.
     - **Scenario Simulator Tab**: Interactive sliders for Specific Yield (`Sy`), Initial TMAT (`WTDt-1`), and Drainage/Flow Factor (`WF`), auto-synchronized to the clicked grid's peatland class (`DB: 0.483`, `UF: 0.362`, `DF: 0.309`) and actual TMAT.
   - **Top 10 Priority Locations Panel (Bottom-Right)**: Ranked table of the 10 most vulnerable grids sorted by highest PFVI & deepest TMAT, with a `Fokus` action that pans/zooms to the grid centroid, opens its popup, and updates the location panel.

3. **Waqf Pathway & Simulator ([`FRONTEND/waqf.html`](FRONTEND/waqf.html) — `/waqf.html`, `/waqf`)**
   - **Potential Productive Cash Waqf Pathway**: Visual 4-stage institutional governance flow (*Cash Waqf Contributions → Productive Waqf Management → Community-Based Prevention → Transparency and Evaluation*).
   - **4-Step Interactive Financing Simulator**:
     - Step 1: Select grid & observation date (live TMAT/PFVI lookup).
     - Step 2: Select community prevention activities (`Peatland Hydrology Monitoring`, `Community Education & Capacity Building`, `Preventive Patrol Support`, `Canal Blocking Rehabilitation`) and cluster scale (`1–5` grids).
     - Step 3: Configure portfolio instruments (`CWLS SWR006`, `Sharia Deposit`, `Real Agroforestry`, `Custom`) or scenario presets and sliders (`P`, `r`, `α`, `F`).
     - Step 4: Annual coverage ratio & 1/5/10-year cumulative benefit projections while keeping principal $P$ intact.
   - **Mathematical Formulas & A4 Print Summary**: Full-width 3-column formula breakdown ($W = P \times r \times \alpha$, $G = \max(0, C - W - F)$) and dedicated `@media print` `#print-summary-only` 1-page A4 PDF report via **Print Summary Sheet**.

---

## Scientific Models & Data Pipeline

### 1. TMAT Hydrology Model (`model/tmat_model.py`)
Daily groundwater table (`tmat_m`) balance ported from `model_tmat_v5` using calibrated parameters in `config/parameters.csv`:
- `UF`: `Sy = 0.362`, `WF_below = 0.1`, `WF_above = 10.0`
- `DF`: `Sy = 0.309`, `WF_below = 0.653`, `WF_above = 100.0`
- `DB`: `Sy = 0.483`, `WF_below = 0.1`, `WF_above = 10.0`

Equation:
- `below = ET0 + WF_below`
- `sementara = WTD_prev + (rain_mm - below) / (1000 * Sy)`
- If `sementara > 0`, recalculate with `ET0 + WF_above` and cap at `WTD <= 0`.

### 2. Peat Fire Vulnerability Index (`model/pfvi_model.py`)
Ported from `mellygsln/peatfr` (Taufik et al., 2022) on a `0–300` scale combining:
- Drought Factor (`calc_df` from `Tmax` and mean annual rainfall `r0_mm`)
- Effective Rainfall (`calc_rf` with `5.1 mm` canopy interception)
- Water Table Factor (`calc_wtf` van Genuchten curve from `WTD`)
- Risk tiers (`classify_pfvi`): `0–75` (*Rendah/Low*), `>75–150` (*Sedang/Moderate*), `>150–225` (*Tinggi/High*), `>225–300` (*Ekstrem/Extreme*).

### 3. Near Real-Time Weather Sync (`model/fetch_dynamical.py`, `scripts/sync_dynamical.py`)
- Pulls daily rainfall from `ucsb-chc-chirps-analysis-final` / `ucsb-chc-chirps-analysis-preliminary` (with `nasa-imerg-analysis-late` ~10 km fallback for the latest ~5 days) via `dynamical.org` Icechunk Zarr stores, and daily `Tmax`, `Tmin` from Open-Meteo `era5_land` (~9 km, with `ecmwf_ifs` tail fallback) bounded to Pulang Pisau.
- Computes FAO-56 Hargreaves–Samani `ET0` and bilinearly interpolates onto the 251 grid centroids.
- Automated daily at `02:00 UTC` via GitHub Actions (`.github/workflows/sync_dynamical.yml`), continuing seamlessly from the last stored date in Supabase (`peat_daily`) without overwriting historical 2001–2019 archives.

---

## API Endpoints (`BACKEND/main.py` / `api/index.py`)

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/`, `/index.html` | Serves PeatGuard Landing Page |
| `GET` | `/map`, `/map.html` | Serves Spatial Map Dashboard |
| `GET` | `/waqf`, `/waqf.html` | Serves Cash Waqf Pathway & Simulator |
| `GET` | `/favicon.ico`, `/favicon.png` | Serves PeatGuard browser favicon |
| `GET` | `/api/health` | Backend health check (`supabase` vs `local_parquet`) & date range |
| `GET` | `/api/data-range`, `/api/latest-date` | Minimum & latest available date |
| `GET` | `/api/geojson` | Clipped Pulang Pisau monitoring grid polygons (251 features) |
| `GET` | `/api/boundary` | Pulang Pisau administrative boundary GeoJSON |
| `GET` | `/api/tmat?date=YYYY-MM-DD` | Daily TMAT, rainfall, `ET0`, and summary stats across all grids |
| `GET` | `/api/pfvi?date=YYYY-MM-DD` | Daily PFVI scores & classifications across all grids |
| `POST` | `/api/simulate-grid` | Daily actual series (`baseline_tmat`, `pfvi`) + custom `Sy`/`WTD`/`WF` scenario |
| `POST` | `/api/sync-dynamical` | Triggers near real-time sync in full local/container environments |

---

## Repository Structure

```text
├── api/
│   └── index.py                  # Vercel ASGI entrypoint (exports BACKEND.main:app)
├── BACKEND/
│   └── main.py                   # FastAPI app (Supabase REST + DuckDB Parquet fallback)
├── config/
│   ├── parameters.csv            # Calibrated TMAT parameters (UF, DF, DB)
│   └── parameters.example.csv
├── DATA/                         # GeoJSON boundaries, clipped grids, historical & realtime Parquet
├── FRONTEND/
│   ├── assets/                   # Hero aerial photo, favicon, team portraits, partner PNG logos
│   ├── index.html                # Landing page
│   ├── map.html                  # Spatial map dashboard
│   └── waqf.html                 # Waqf financing pathway & simulator
├── model/
│   ├── tmat_model.py             # Daily TMAT v5 water balance engine
│   ├── pfvi_model.py             # Daily PFVI fire vulnerability engine
│   ├── fetch_dynamical.py        # dynamical.org Icechunk Zarr extractor + Hargreaves–Samani ET0
│   ├── optimization.py           # Optional NSGA-II parameter calibration
│   ├── evaluation.py             # Calibration/validation metrics
│   └── plots.py                  # Optional Pareto & observed-vs-modeled plots
├── scripts/
│   ├── clip_grid.py              # Clips grid polygons to Pulang Pisau boundary
│   ├── sync_dynamical.py         # CLI sync: dynamical.org -> TMAT & PFVI -> Supabase / Parquet
│   └── upload_to_supabase.py     # Initial bulk loader to Supabase PostgreSQL
├── supabase/
│   └── schema.sql                # PostgreSQL schema + public read RLS policies
├── tests/
│   ├── test_tmat.py              # Hydrology model unit tests
│   └── test_pfvi_and_clip.py     # PFVI, GeoJSON invariants, & FastAPI route/UI tests
├── .github/workflows/
│   └── sync_dynamical.yml        # Daily cron sync workflow (Python 3.12)
├── Dockerfile                    # Container build (uvicorn BACKEND.main:app on port 7860)
├── requirements.txt              # Lightweight dependencies for Vercel serverless runtime
├── requirements-local.txt        # Full local development, dynamical.org pipeline, & test deps
├── run_model.py                  # Standalone CLI for TMAT calibration/simulation
└── vercel.json                   # Vercel rewrite routing all requests to /api/index
```

---

## Local Setup & Testing

### 1. Install Dependencies
Vercel uses the minimal `requirements.txt`. For full local development (DuckDB, NumPy, xarray, Icechunk, pytest), install `requirements-local.txt`:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-local.txt
```

### 2. Configure Environment (Optional for Cloud Supabase Mode)
Copy `.env.example` to `.env` and fill in `SUPABASE_URL` and `SUPABASE_KEY` (or leave unset to run against local DuckDB Parquet files in `DATA/`):

```powershell
Copy-Item .env.example .env
```

### 3. Run Local Web Server
```powershell
uvicorn BACKEND.main:app --host 127.0.0.1 --port 8000 --reload
```
Open `http://127.0.0.1:8000/` in your browser.

### 4. Run Automated Tests
```powershell
python -m pytest -q
```

### 5. Standalone Pipeline & CLI Commands
```powershell
# Sync latest weather -> TMAT & PFVI (local Parquet or Supabase)
python scripts/sync_dynamical.py

# Run standalone TMAT v5 simulation CLI
python run_model.py --input DATA/sample/example_input.csv --params config/parameters.csv --output outputs/tmat_daily.csv
```

---

## Deployment

- **Vercel Serverless (`vercel.json` + `.vercelignore`)**: Automatically deploys on push, bundling `api/`, `BACKEND/`, `FRONTEND/`, `config/`, and small GeoJSON layers while serving historical/realtime time-series data from Supabase.
- **Docker**: Builds with `python:3.11-slim` (`Dockerfile`) running `uvicorn BACKEND.main:app --host 0.0.0.0 --port 7860`.

## License & Security Notes
- Do not commit `.env`, credentials, or large raw NetCDF/temporary files (protected by `.gitignore`).
- The Waqf Financing Simulator provides illustrative conceptual modeling only and does not process or manage live financial transactions.
