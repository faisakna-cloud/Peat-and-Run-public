"""Pipeline penarik data cuaca near real-time (2020-sekarang).

Sumber data:
1. UCSB CHC CHIRPS v3 (0.05 deg / ~5 km, Icechunk Zarr di dynamical.org):
   - ucsb-chc-chirps-analysis-final (1981 - bulan lalu)
   - ucsb-chc-chirps-analysis-preliminary (2025 - ~5 hari terakhir)
2. NASA IMERG Analysis Late (0.10 deg / ~10 km, half-hourly, Icechunk Zarr di dynamical.org):
   - nasa-imerg-analysis-late: fallback utama curah hujan saat CHIRPS belum rilis.
3. Open-Meteo Historical Weather API (ERA5-Land ~9 km + ECMWF IFS fallback):
   - era5_land (0.10 deg / ~9 km, lag ~5 hari): Tmax & Tmin harian utama untuk
     Hargreaves-Samani ET0 & PFVI (konsisten dengan historis CHIRTS-ERA5 2001-2019).
   - ecmwf_ifs (~9 km, real-time): fallback suhu untuk ~5 hari terbaru saat ERA5-Land belum rilis.
4. NOAA GEFS Analysis (0.25 deg / ~28 km, Icechunk Zarr di dynamical.org):
   - noaa-gefs-analysis: hanya digunakan sebagai fallback darurat lapis terakhir jika
     CHIRPS & IMERG Late belum terbit atau Open-Meteo gagal diakses.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import icechunk
import numpy as np
import pandas as pd
import xarray as xr

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_GRID_PATH = BASE_DIR / "DATA" / "Grid_Gambut_Pulang_Pisau.geojson"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Bounding box Kabupaten Pulang Pisau (sedikit dilebihkan untuk interpolasi tepi)
BBOX_LON_MIN = 113.45
BBOX_LON_MAX = 114.45
BBOX_LAT_MIN = -3.50
BBOX_LAT_MAX = -2.00

# Grid teratur 0.1 deg (~9 km) untuk sync harian & 0.2 deg (~22 km) untuk backfill panjang
ERA5_LAND_01_LATS = [round(-3.5 + 0.1 * i, 1) for i in range(16)]
ERA5_LAND_01_LONS = [round(113.4 + 0.1 * j, 1) for j in range(12)]
ERA5_LAND_02_LATS = [round(-3.6 + 0.2 * i, 1) for i in range(9)]
ERA5_LAND_02_LONS = [round(113.3 + 0.2 * j, 1) for j in range(7)]


def _open_icechunk_zarr(collection_id: str) -> xr.Dataset:
    url = f"https://stac.dynamical.org/{collection_id}/collection.json"
    req = urllib.request.Request(url, headers={"User-Agent": "RAWAT-GAMBUT/1.0"})
    with urllib.request.urlopen(req, timeout=20) as res:
        meta = json.loads(res.read().decode("utf-8"))
    href = meta["assets"]["icechunk-https"]["href"]
    if hasattr(icechunk, "http_storage"):
        storage = icechunk.http_storage(href)
    else:
        # Fallback untuk icechunk 1.x (Python 3.11) via S3 anonymous storage
        from urllib.parse import urlparse

        parsed = urlparse(href)
        host_parts = parsed.netloc.split(".")
        bucket = host_parts[0]
        region = host_parts[2] if len(host_parts) > 3 and host_parts[1] == "s3" else "us-west-2"
        prefix = parsed.path.lstrip("/")
        storage = icechunk.s3_storage(bucket=bucket, prefix=prefix, region=region, anonymous=True)
    repo = icechunk.Repository.open(storage)
    session = repo.readonly_session("main")
    return xr.open_zarr(session.store, consolidated=False)


def _select_bbox(ds: xr.Dataset, start_date: str, end_date: str) -> xr.Dataset:
    lat_vals = ds.latitude.values
    lat_slice = (
        slice(BBOX_LAT_MAX, BBOX_LAT_MIN)
        if lat_vals[0] > lat_vals[-1]
        else slice(BBOX_LAT_MIN, BBOX_LAT_MAX)
    )
    lon_slice = slice(BBOX_LON_MIN, BBOX_LON_MAX)
    return ds.sel(
        time=slice(start_date, end_date),
        latitude=lat_slice,
        longitude=lon_slice,
    )


def load_grid_centroids(grid_geojson_path: Path = DEFAULT_GRID_PATH) -> pd.DataFrame:
    """Membaca centroid (longitude, latitude), grid_id, dan kelas_gambut dari GeoJSON."""
    with open(grid_geojson_path, "r", encoding="utf-8") as f:
        fc = json.load(f)
    rows = []
    for feat in fc.get("features", []):
        props = feat.get("properties", {})
        gid = props.get("grid_id")
        lon = props.get("longitude")
        lat = props.get("latitude")
        if gid is None or lon is None or lat is None:
            continue
        rows.append({
            "grid_id": str(gid),
            "site": str(props.get("kelas_gambut") or "DF").strip(),
            "longitude": float(lon),
            "latitude": float(lat),
        })
    return pd.DataFrame(rows).drop_duplicates(subset=["grid_id"]).reset_index(drop=True)


def hargreaves_samani_et0(
    tmax_c: np.ndarray,
    tmin_c: np.ndarray,
    lat_deg: np.ndarray,
    day_of_year: np.ndarray,
) -> np.ndarray:
    """Menghitung ET0 harian (mm/hari) dengan metode Hargreaves-Samani (FAO-56)."""
    tmax = np.asarray(tmax_c, dtype=float)
    tmin = np.asarray(tmin_c, dtype=float)
    tmean = 0.5 * (tmax + tmin)
    tdiff = np.maximum(0.0, tmax - tmin)

    phi = np.deg2rad(np.asarray(lat_deg, dtype=float))
    j = np.asarray(day_of_year, dtype=float)
    dr = 1.0 + 0.033 * np.cos(2.0 * np.pi * j / 365.0)
    delta = 0.409 * np.sin(2.0 * np.pi * j / 365.0 - 1.39)
    arg = np.clip(-np.tan(phi) * np.tan(delta), -1.0, 1.0)
    ws = np.arccos(arg)

    # Radiasi ekstraterestrial Ra (MJ m-2 day-1) dan konversi ke mm/hari (1/2.45)
    gsc = 0.0820
    ra = (24.0 * 60.0 / np.pi) * gsc * dr * (
        ws * np.sin(phi) * np.sin(delta) + np.cos(phi) * np.cos(delta) * np.sin(ws)
    )
    ra_mm = ra / 2.45
    et0 = 0.0023 * ra_mm * (tmean + 17.8) * np.sqrt(tdiff)
    return np.maximum(0.5, et0)


def _interp_to_grids(da: xr.DataArray, grid_df: pd.DataFrame) -> np.ndarray:
    """Interpolasi spasial bilinear (pure NumPy) ke koordinat centroid grid Pulang Pisau."""
    if da.latitude.values[0] > da.latitude.values[-1]:
        da = da.sortby("latitude")
    if da.longitude.values[0] > da.longitude.values[-1]:
        da = da.sortby("longitude")

    lats = da.latitude.values.astype(float)
    lons = da.longitude.values.astype(float)
    vals = da.values.astype(float)  # shape (T, H, W)

    qlats = np.clip(grid_df["latitude"].values.astype(float), lats[0], lats[-1])
    qlons = np.clip(grid_df["longitude"].values.astype(float), lons[0], lons[-1])

    iy1 = np.clip(np.searchsorted(lats, qlats, side="right"), 1, len(lats) - 1)
    iy0 = iy1 - 1
    ix1 = np.clip(np.searchsorted(lons, qlons, side="right"), 1, len(lons) - 1)
    ix0 = ix1 - 1

    wy = (qlats - lats[iy0]) / np.maximum(lats[iy1] - lats[iy0], 1e-12)
    wx = (qlons - lons[ix0]) / np.maximum(lons[ix1] - lons[ix0], 1e-12)

    v00 = vals[:, iy0, ix0]
    v01 = vals[:, iy0, ix1]
    v10 = vals[:, iy1, ix0]
    v11 = vals[:, iy1, ix1]

    # Bilinear dengan fallback bobot valid jika ada sel laut NaN
    w00 = (1.0 - wy) * (1.0 - wx)
    w01 = (1.0 - wy) * wx
    w10 = wy * (1.0 - wx)
    w11 = wy * wx

    out = np.empty((vals.shape[0], len(qlats)), dtype=float)
    for t in range(vals.shape[0]):
        c00, c01, c10, c11 = v00[t], v01[t], v10[t], v11[t]
        m00, m01, m10, m11 = np.isfinite(c00), np.isfinite(c01), np.isfinite(c10), np.isfinite(c11)
        wsum = (
            np.where(m00, w00, 0.0)
            + np.where(m01, w01, 0.0)
            + np.where(m10, w10, 0.0)
            + np.where(m11, w11, 0.0)
        )
        vsum = (
            np.where(m00, c00 * w00, 0.0)
            + np.where(m01, c01 * w01, 0.0)
            + np.where(m10, c10 * w10, 0.0)
            + np.where(m11, c11 * w11, 0.0)
        )
        out[t] = np.where(wsum > 0, vsum / np.where(wsum > 0, wsum, 1.0), np.nan)
    return out


def fetch_chirps_daily_rain(
    start_date: str,
    end_date: str,
    grid_df: pd.DataFrame,
) -> pd.DataFrame:
    """Tarik curah hujan harian CHIRPS v3 (final + preliminary) dalam mm/hari."""
    pieces = []

    # Jika seluruh rentang mulai >= 2025-01-01, coba pakai stream preliminary terlebih dahulu (jauh lebih cepat)
    if start_date >= "2025-01-01":
        ds_prelim = _open_icechunk_zarr("ucsb-chc-chirps-analysis-preliminary")
        prelim_last = pd.Timestamp(ds_prelim.time.values[-1]).strftime("%Y-%m-%d")
        if start_date <= prelim_last:
            p_end = min(end_date, prelim_last)
            sub_p = _select_bbox(ds_prelim, start_date, p_end)["precipitation_surface"].compute()
            if sub_p.sizes.get("time", 0) > 0:
                pieces.append(sub_p * 86400.0)
    else:
        ds_final = _open_icechunk_zarr("ucsb-chc-chirps-analysis-final")
        final_last = pd.Timestamp(ds_final.time.values[-1]).strftime("%Y-%m-%d")
        if start_date <= final_last:
            f_end = min(end_date, final_last)
            sub_f = _select_bbox(ds_final, start_date, f_end)["precipitation_surface"].compute()
            if sub_f.sizes.get("time", 0) > 0:
                pieces.append(sub_f * 86400.0)

        if end_date > final_last:
            p_start = max(start_date, (pd.Timestamp(final_last) + pd.Timedelta(days=1)).strftime("%Y-%m-%d"))
            ds_prelim = _open_icechunk_zarr("ucsb-chc-chirps-analysis-preliminary")
            prelim_last = pd.Timestamp(ds_prelim.time.values[-1]).strftime("%Y-%m-%d")
            if p_start <= prelim_last:
                p_end = min(end_date, prelim_last)
                sub_p = _select_bbox(ds_prelim, p_start, p_end)["precipitation_surface"].compute()
                if sub_p.sizes.get("time", 0) > 0:
                    pieces.append(sub_p * 86400.0)

    if not pieces:
        return pd.DataFrame(columns=["date", "grid_id", "rain_mm"])

    rain_da = xr.concat(pieces, dim="time") if len(pieces) > 1 else pieces[0]
    rain_da = rain_da.sortby("time")
    vals = _interp_to_grids(rain_da, grid_df)  # shape (time, grid)
    dates = pd.to_datetime(rain_da.time.values).strftime("%Y-%m-%d")

    records = []
    for t_idx, d_str in enumerate(dates):
        for g_idx, gid in enumerate(grid_df["grid_id"].values):
            v = float(vals[t_idx, g_idx])
            records.append({
                "date": d_str,
                "grid_id": gid,
                "rain_mm": max(0.0, v if np.isfinite(v) else 0.0),
            })
    return pd.DataFrame(records)


def get_latest_collection_date(collection_id: str) -> str:
    """Mengembalikan tanggal terakhir (YYYY-MM-DD) yang tersedia di koleksi dynamical.org."""
    ds = _open_icechunk_zarr(collection_id)
    return pd.Timestamp(ds.time.values[-1]).strftime("%Y-%m-%d")


def fetch_imerg_late_daily_rain(
    start_date: str,
    end_date: str,
    grid_df: pd.DataFrame,
) -> pd.DataFrame:
    """Tarik curah hujan harian NASA IMERG Analysis Late (~10 km) dalam mm/hari."""
    ds_imerg = _open_icechunk_zarr("nasa-imerg-analysis-late")
    imerg_last = pd.Timestamp(ds_imerg.time.values[-1]).strftime("%Y-%m-%d")
    eff_end = min(end_date, imerg_last)
    if start_date > eff_end:
        return pd.DataFrame(columns=["date", "grid_id", "imerg_rain_mm"])

    sub = _select_bbox(ds_imerg, start_date, f"{eff_end}T23:59:59")["precipitation_surface"].compute()
    if sub.sizes.get("time", 0) == 0:
        return pd.DataFrame(columns=["date", "grid_id", "imerg_rain_mm"])

    daily_rain = sub.resample(time="1D").mean() * 86400.0
    rain_vals = _interp_to_grids(daily_rain, grid_df)
    dates = pd.to_datetime(daily_rain.time.values).strftime("%Y-%m-%d")

    records = []
    for t_idx, d_str in enumerate(dates):
        for g_idx, gid in enumerate(grid_df["grid_id"].values):
            v = float(rain_vals[t_idx, g_idx])
            records.append({
                "date": d_str,
                "grid_id": gid,
                "imerg_rain_mm": max(0.0, v if np.isfinite(v) else 0.0),
            })
    return pd.DataFrame(records)


def fetch_gefs_daily_weather(
    start_date: str,
    end_date: str,
    grid_df: pd.DataFrame,
) -> pd.DataFrame:
    """Tarik Tmax, Tmin harian (plus rain_mm fallback) dari NOAA GEFS Analysis."""
    ds_gefs = _open_icechunk_zarr("noaa-gefs-analysis")
    gefs_last = pd.Timestamp(ds_gefs.time.values[-1]).strftime("%Y-%m-%d")
    eff_end = min(end_date, gefs_last)
    if start_date > eff_end:
        return pd.DataFrame(columns=["date", "grid_id", "Tmax", "Tmin", "gefs_rain_mm"])

    # Tarik sampai jam 23:59:59 pada eff_end
    sub = _select_bbox(ds_gefs, start_date, f"{eff_end}T23:59:59")[
        ["maximum_temperature_2m", "minimum_temperature_2m", "precipitation_surface"]
    ].compute()

    if sub.sizes.get("time", 0) == 0:
        return pd.DataFrame(columns=["date", "grid_id", "Tmax", "Tmin", "gefs_rain_mm"])

    daily_tmax = sub["maximum_temperature_2m"].resample(time="1D").max()
    daily_tmin = sub["minimum_temperature_2m"].resample(time="1D").min()
    daily_rain = sub["precipitation_surface"].resample(time="1D").mean() * 86400.0

    tmax_vals = _interp_to_grids(daily_tmax, grid_df)
    tmin_vals = _interp_to_grids(daily_tmin, grid_df)
    rain_vals = _interp_to_grids(daily_rain, grid_df)

    dates = pd.to_datetime(daily_tmax.time.values).strftime("%Y-%m-%d")
    records = []
    for t_idx, d_str in enumerate(dates):
        for g_idx, gid in enumerate(grid_df["grid_id"].values):
            tmax_v = float(tmax_vals[t_idx, g_idx])
            tmin_v = float(tmin_vals[t_idx, g_idx])
            rain_v = float(rain_vals[t_idx, g_idx])
            records.append({
                "date": d_str,
                "grid_id": gid,
                "Tmax": tmax_v if np.isfinite(tmax_v) else 32.0,
                "Tmin": min(tmax_v, tmin_v) if np.isfinite(tmin_v) else 24.0,
                "gefs_rain_mm": max(0.0, rain_v if np.isfinite(rain_v) else 0.0),
            })
    return pd.DataFrame(records)


def _fetch_json_with_retry(url: str, timeout: float = 45.0, max_retries: int = 4):
    """Mengambil JSON HTTP dengan retry & backoff (menghormati Retry-After pada 429)."""
    delay = 2.0
    for attempt in range(max_retries):
        req = urllib.request.Request(url, headers={"User-Agent": "RAWAT-GAMBUT/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait_s = float(retry_after) + 1.0 if retry_after and retry_after.isdigit() else 62.0
                # Jangan menunggu berjam-jam secara diam-diam; tunggu hanya bila jeda per-menit (<= 90s)
                if wait_s <= 90.0 and attempt < max_retries - 1:
                    time.sleep(wait_s)
                    continue
                raise
            if exc.code in (500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(delay)
                delay *= 2.0
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < max_retries - 1:
                time.sleep(delay)
                delay *= 2.0
                continue
            raise


def get_open_meteo_era5_land_latest_date() -> str:
    """Mengembalikan tanggal terbaru (YYYY-MM-DD) yang tersedia di Open-Meteo ERA5-Land."""
    end_dt = pd.Timestamp.utcnow().date()
    start_dt = end_dt - pd.Timedelta(days=21)
    url = (
        f"{OPEN_METEO_ARCHIVE_URL}?latitude=-2.75&longitude=114.0"
        f"&start_date={start_dt}&end_date={end_dt}"
        "&daily=temperature_2m_max&models=era5_land&timezone=Asia%2FJakarta"
    )
    payload = _fetch_json_with_retry(url, timeout=20.0)
    daily = payload.get("daily", {})
    valid = [
        t for t, v in zip(daily.get("time", []), daily.get("temperature_2m_max", []))
        if v is not None
    ]
    return valid[-1] if valid else "2019-12-31"


def _to_float_array(values: list) -> np.ndarray:
    return np.array([np.nan if v is None else float(v) for v in values], dtype=float)


def _active_bilinear_corners(
    lats: list[float],
    lons: list[float],
    grid_df: pd.DataFrame,
) -> list[tuple[int, int]]:
    """Mengembalikan daftar indeks sudut (i_lat, j_lon) aktif untuk interpolasi centroid."""
    lat_arr = np.asarray(lats, dtype=float)
    lon_arr = np.asarray(lons, dtype=float)
    qlats = np.clip(grid_df["latitude"].values.astype(float), lat_arr[0], lat_arr[-1])
    qlons = np.clip(grid_df["longitude"].values.astype(float), lon_arr[0], lon_arr[-1])
    iy1 = np.clip(np.searchsorted(lat_arr, qlats, side="right"), 1, len(lat_arr) - 1)
    ix1 = np.clip(np.searchsorted(lon_arr, qlons, side="right"), 1, len(lon_arr) - 1)
    corners: set[tuple[int, int]] = set()
    for y0, y1, x0, x1 in zip(iy1 - 1, iy1, ix1 - 1, ix1):
        corners.update([(int(y0), int(x0)), (int(y0), int(x1)), (int(y1), int(x0)), (int(y1), int(x1))])
    return sorted(corners)


def fetch_open_meteo_daily_temp(
    start_date: str,
    end_date: str,
    grid_df: pd.DataFrame,
    chunk_days: int = 180,
) -> pd.DataFrame:
    """Tarik Tmax & Tmin harian dari Open-Meteo ERA5-Land (~9 km) + ECMWF IFS fallback.

    Untuk menghemat kuota Open-Meteo pada backfill multi-tahun (> 45 hari), query otomatis
    memakai sudut aktif 0.2 deg (38 titik) dan hanya menarik model `ecmwf_ifs` pada rentang
    14 hari terakhir; sync harian/pendek tetap memakai resolusi penuh 0.1 deg (99 titik).
    """
    if start_date > end_date:
        return pd.DataFrame(columns=["date", "grid_id", "Tmax", "Tmin", "temp_source"])

    total_span_days = (pd.Timestamp(end_date) - pd.Timestamp(start_date)).days + 1
    if total_span_days > 45:
        grid_lats, grid_lons = ERA5_LAND_02_LATS, ERA5_LAND_02_LONS
    else:
        grid_lats, grid_lons = ERA5_LAND_01_LATS, ERA5_LAND_01_LONS

    corners = _active_bilinear_corners(grid_lats, grid_lons, grid_df)
    pts_lat = ",".join(str(grid_lats[i]) for i, _ in corners)
    pts_lon = ",".join(str(grid_lons[j]) for _, j in corners)
    n_lats = len(grid_lats)
    n_lons = len(grid_lons)
    era5_cutoff = pd.Timestamp.utcnow().tz_localize(None).normalize() - pd.Timedelta(days=14)

    pieces = []
    cur_start = pd.Timestamp(start_date)
    final_end = pd.Timestamp(end_date)

    while cur_start <= final_end:
        cur_end = min(final_end, cur_start + pd.Timedelta(days=chunk_days - 1))
        need_ifs = cur_end >= era5_cutoff
        models_param = "era5_land,ecmwf_ifs" if need_ifs else "era5_land"

        url = (
            f"{OPEN_METEO_ARCHIVE_URL}?latitude={pts_lat}&longitude={pts_lon}"
            f"&start_date={cur_start.strftime('%Y-%m-%d')}"
            f"&end_date={cur_end.strftime('%Y-%m-%d')}"
            "&daily=temperature_2m_max,temperature_2m_min"
            f"&models={models_param}&timezone=Asia%2FJakarta"
        )
        res_list = _fetch_json_with_retry(url, timeout=60.0)
        if isinstance(res_list, dict):
            res_list = [res_list]

        dates_str = res_list[0]["daily"]["time"]
        n_t = len(dates_str)
        tmax_e5 = np.full((n_t, n_lats, n_lons), np.nan, dtype=float)
        tmin_e5 = np.full((n_t, n_lats, n_lons), np.nan, dtype=float)
        tmax_ifs = np.full((n_t, n_lats, n_lons), np.nan, dtype=float)
        tmin_ifs = np.full((n_t, n_lats, n_lons), np.nan, dtype=float)

        for (i_lat, j_lon), pt in zip(corners, res_list):
            daily = pt.get("daily", {})
            if need_ifs:
                e5_max_key, e5_min_key = "temperature_2m_max_era5_land", "temperature_2m_min_era5_land"
                ifs_max_key, ifs_min_key = "temperature_2m_max_ecmwf_ifs", "temperature_2m_min_ecmwf_ifs"
                tmax_ifs[:, i_lat, j_lon] = _to_float_array(daily.get(ifs_max_key, [None] * n_t))
                tmin_ifs[:, i_lat, j_lon] = _to_float_array(daily.get(ifs_min_key, [None] * n_t))
            else:
                e5_max_key, e5_min_key = "temperature_2m_max", "temperature_2m_min"
            tmax_e5[:, i_lat, j_lon] = _to_float_array(daily.get(e5_max_key, [None] * n_t))
            tmin_e5[:, i_lat, j_lon] = _to_float_array(daily.get(e5_min_key, [None] * n_t))

        t_coords = pd.to_datetime(dates_str)
        da_tmax_e5 = xr.DataArray(tmax_e5, coords={"time": t_coords, "latitude": grid_lats, "longitude": grid_lons}, dims=("time", "latitude", "longitude"))
        da_tmin_e5 = xr.DataArray(tmin_e5, coords={"time": t_coords, "latitude": grid_lats, "longitude": grid_lons}, dims=("time", "latitude", "longitude"))
        v_tmax_e5 = _interp_to_grids(da_tmax_e5, grid_df)
        v_tmin_e5 = _interp_to_grids(da_tmin_e5, grid_df)

        if need_ifs:
            da_tmax_ifs = xr.DataArray(tmax_ifs, coords={"time": t_coords, "latitude": grid_lats, "longitude": grid_lons}, dims=("time", "latitude", "longitude"))
            da_tmin_ifs = xr.DataArray(tmin_ifs, coords={"time": t_coords, "latitude": grid_lats, "longitude": grid_lons}, dims=("time", "latitude", "longitude"))
            v_tmax_ifs = _interp_to_grids(da_tmax_ifs, grid_df)
            v_tmin_ifs = _interp_to_grids(da_tmin_ifs, grid_df)
            has_ifs = np.isfinite(v_tmax_ifs) & np.isfinite(v_tmin_ifs)
        else:
            v_tmax_ifs = v_tmin_ifs = None
            has_ifs = np.zeros_like(v_tmax_e5, dtype=bool)

        has_e5 = np.isfinite(v_tmax_e5) & np.isfinite(v_tmin_e5)

        for t_idx, d_str in enumerate(dates_str):
            for g_idx, gid in enumerate(grid_df["grid_id"].values):
                if has_e5[t_idx, g_idx]:
                    tmax_v = float(v_tmax_e5[t_idx, g_idx])
                    tmin_v = float(v_tmin_e5[t_idx, g_idx])
                    src = "era5_land"
                elif has_ifs[t_idx, g_idx]:
                    tmax_v = float(v_tmax_ifs[t_idx, g_idx])
                    tmin_v = float(v_tmin_ifs[t_idx, g_idx])
                    src = "ecmwf_ifs"
                else:
                    continue
                pieces.append({
                    "date": d_str,
                    "grid_id": gid,
                    "Tmax": tmax_v,
                    "Tmin": min(tmax_v, tmin_v),
                    "temp_source": src,
                })

        cur_start = cur_end + pd.Timedelta(days=1)

    if not pieces:
        return pd.DataFrame(columns=["date", "grid_id", "Tmax", "Tmin", "temp_source"])
    return pd.DataFrame(pieces)


def fetch_daily_weather_for_grids(
    start_date: str,
    end_date: str,
    grid_geojson_path: Path = DEFAULT_GRID_PATH,
) -> pd.DataFrame:
    """Menggabungkan curah hujan (CHIRPS -> IMERG Late -> GEFS) & suhu (ERA5-Land -> ECMWF IFS).

    Prioritas curah hujan harian per tanggal:
    1. chirps_v3 (~5 km)
    2. imerg_late (~10 km, untuk hari-hari terbaru saat CHIRPS belum rilis)
    3. noaa_gefs_fallback (~28 km, hanya jika CHIRPS & IMERG Late belum tersedia)

    Prioritas suhu udara harian (Tmax, Tmin):
    1. era5_land (~9 km, konsisten dengan CHIRTS-ERA5)
    2. ecmwf_ifs (~9 km, untuk ~5 hari terbaru saat ERA5-Land belum rilis)
    3. noaa_gefs (darurat jika Open-Meteo tidak tersedia)

    Output berkolom: date, site, grid_id, rain_mm, ET0, Tmax, Tmin, rain_source, temp_source
    (siap langsung untuk model/tmat_model.py dan model/pfvi_model.py).
    """
    grid_df = load_grid_centroids(grid_geojson_path)
    if grid_df.empty:
        raise ValueError(f"Tidak ada grid ditemukan pada {grid_geojson_path}")

    all_requested_dates = pd.date_range(start_date, end_date, freq="D").strftime("%Y-%m-%d").tolist()
    if not all_requested_dates:
        return pd.DataFrame(
            columns=["date", "site", "grid_id", "rain_mm", "ET0", "Tmax", "Tmin", "rain_source", "temp_source"]
        )

    chirps_df = fetch_chirps_daily_rain(start_date, end_date, grid_df)
    chirps_dates = set(chirps_df["date"].unique()) if not chirps_df.empty else set()
    missing_after_chirps = sorted(set(all_requested_dates) - chirps_dates)

    if missing_after_chirps:
        imerg_df = fetch_imerg_late_daily_rain(missing_after_chirps[0], missing_after_chirps[-1], grid_df)
    else:
        imerg_df = pd.DataFrame(columns=["date", "grid_id", "imerg_rain_mm"])

    imerg_dates = set(imerg_df["date"].unique()) if not imerg_df.empty else set()
    missing_after_imerg = sorted(set(missing_after_chirps) - imerg_dates)

    # Tarik NOAA GEFS hanya jika ada tanggal yang belum tercakup CHIRPS & IMERG Late
    if missing_after_imerg:
        gefs_df = fetch_gefs_daily_weather(missing_after_imerg[0], missing_after_imerg[-1], grid_df)
    else:
        gefs_df = pd.DataFrame(columns=["date", "grid_id", "Tmax", "Tmin", "gefs_rain_mm"])

    gefs_dates = set(gefs_df["date"].unique()) if not gefs_df.empty else set()
    available_rain_dates = sorted(chirps_dates | imerg_dates | gefs_dates)
    if not available_rain_dates:
        return pd.DataFrame(
            columns=["date", "site", "grid_id", "rain_mm", "ET0", "Tmax", "Tmin", "rain_source", "temp_source"]
        )

    try:
        temp_df = fetch_open_meteo_daily_temp(available_rain_dates[0], available_rain_dates[-1], grid_df)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RuntimeError(
                "Open-Meteo mengembalikan HTTP 429 (rate limit). "
                "Tunggu reset kuota agar suhu tidak jatuh kembali ke NOAA GEFS yang bias panas."
            ) from exc
        raise

    # Susun rangka tanggal x grid untuk tanggal yang memiliki data hujan aktual
    frame = pd.MultiIndex.from_product(
        [available_rain_dates, grid_df["grid_id"].values],
        names=["date", "grid_id"],
    ).to_frame(index=False)

    merged = frame.merge(grid_df[["grid_id", "site", "latitude"]], on="grid_id", how="left")
    merged = merged.merge(chirps_df, on=["date", "grid_id"], how="left")
    merged = merged.merge(imerg_df, on=["date", "grid_id"], how="left")
    if not gefs_df.empty:
        merged = merged.merge(
            gefs_df.rename(columns={"Tmax": "gefs_Tmax", "Tmin": "gefs_Tmin"}),
            on=["date", "grid_id"],
            how="left",
        )
    else:
        merged["gefs_Tmax"] = np.nan
        merged["gefs_Tmin"] = np.nan
        merged["gefs_rain_mm"] = np.nan

    merged = merged.merge(temp_df, on=["date", "grid_id"], how="left")

    has_chirps = merged["rain_mm"].notna()
    has_imerg = (~has_chirps) & merged["imerg_rain_mm"].notna()
    has_gefs = (~has_chirps) & (~has_imerg) & merged["gefs_rain_mm"].notna()
    merged = merged[has_chirps | has_imerg | has_gefs].copy()

    has_chirps = merged["rain_mm"].notna()
    has_imerg = (~has_chirps) & merged["imerg_rain_mm"].notna()
    merged["rain_source"] = np.where(
        has_chirps,
        "chirps_v3",
        np.where(has_imerg, "imerg_late", "noaa_gefs_fallback"),
    )
    merged["rain_mm"] = (
        merged["rain_mm"]
        .fillna(merged["imerg_rain_mm"])
        .fillna(merged["gefs_rain_mm"])
    )

    has_om_temp = merged["Tmax"].notna() & merged["Tmin"].notna()
    merged["temp_source"] = np.where(
        has_om_temp,
        merged["temp_source"].fillna("era5_land"),
        "noaa_gefs",
    )
    merged["Tmax"] = merged["Tmax"].fillna(merged["gefs_Tmax"]).fillna(32.0)
    merged["Tmin"] = np.minimum(
        merged["Tmax"].values,
        merged["Tmin"].fillna(merged["gefs_Tmin"]).fillna(24.0).values,
    )

    doy = pd.to_datetime(merged["date"]).dt.day_of_year.values
    merged["ET0"] = hargreaves_samani_et0(
        merged["Tmax"].values,
        merged["Tmin"].values,
        merged["latitude"].values,
        doy,
    )

    cols = ["date", "site", "grid_id", "rain_mm", "ET0", "Tmax", "Tmin", "rain_source", "temp_source"]
    return merged[cols].sort_values(["grid_id", "date"]).reset_index(drop=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Tarik data cuaca harian Pulang Pisau dari dynamical.org")
    parser.add_argument("--start", required=True, help="Tanggal mulai YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Tanggal akhir YYYY-MM-DD")
    parser.add_argument("--output", help="Opsional path CSV keluaran")
    args = parser.parse_args()

    out_df = fetch_daily_weather_for_grids(args.start, args.end)
    print(f"Berhasil menarik {len(out_df)} baris ({out_df['date'].min()} s.d. {out_df['date'].max()})")
    if args.output:
        out_df.to_csv(args.output, index=False)
        print(f"Tersimpan ke {args.output}")
