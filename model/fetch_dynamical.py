"""Pipeline penarik data cuaca near real-time (2020-sekarang) dari dynamical.org.

Sumber data:
1. UCSB CHC CHIRPS v3 (0.05 deg / ~5 km, Icechunk Zarr):
   - ucsb-chc-chirps-analysis-final (1981 - bulan lalu)
   - ucsb-chc-chirps-analysis-preliminary (2025 - ~5 hari terakhir)
2. NASA IMERG Analysis Late (0.10 deg / ~10 km, half-hourly, Icechunk Zarr):
   - nasa-imerg-analysis-late: fallback utama curah hujan saat CHIRPS belum rilis.
3. NOAA GEFS Analysis (0.25 deg / ~28 km, 3-hourly, Icechunk Zarr):
   - noaa-gefs-analysis (2000 - hari ini): Tmax, Tmin untuk Hargreaves-Samani ET0 & PFVI,
     serta fallback curah hujan lapis terakhir bila IMERG Late belum tersedia.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import icechunk
import numpy as np
import pandas as pd
import xarray as xr

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_GRID_PATH = BASE_DIR / "DATA" / "Grid_Gambut_Pulang_Pisau.geojson"

# Bounding box Kabupaten Pulang Pisau (sedikit dilebihkan untuk interpolasi tepi)
BBOX_LON_MIN = 113.45
BBOX_LON_MAX = 114.45
BBOX_LAT_MIN = -3.50
BBOX_LAT_MAX = -2.00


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


def fetch_daily_weather_for_grids(
    start_date: str,
    end_date: str,
    grid_geojson_path: Path = DEFAULT_GRID_PATH,
) -> pd.DataFrame:
    """Menggabungkan CHIRPS (~5 km), IMERG Late (~10 km fallback), & NOAA GEFS untuk semua grid.

    Prioritas curah hujan harian per tanggal:
    1. chirps_v3 (~5 km)
    2. imerg_late (~10 km, untuk hari-hari terbaru saat CHIRPS belum rilis)
    3. noaa_gefs_fallback (~28 km, jika IMERG Late juga belum tersedia)

    Output berkolom: date, site, grid_id, rain_mm, ET0, Tmax, Tmin, rain_source
    (siap langsung untuk model/tmat_model.py dan model/pfvi_model.py).
    """
    grid_df = load_grid_centroids(grid_geojson_path)
    if grid_df.empty:
        raise ValueError(f"Tidak ada grid ditemukan pada {grid_geojson_path}")

    gefs_df = fetch_gefs_daily_weather(start_date, end_date, grid_df)
    if gefs_df.empty:
        return pd.DataFrame(columns=["date", "site", "grid_id", "rain_mm", "ET0", "Tmax", "Tmin", "rain_source"])

    chirps_df = fetch_chirps_daily_rain(start_date, end_date, grid_df)
    chirps_dates = set(chirps_df["date"].unique()) if not chirps_df.empty else set()
    missing_dates = sorted(set(gefs_df["date"].unique()) - chirps_dates)

    if missing_dates:
        imerg_df = fetch_imerg_late_daily_rain(missing_dates[0], missing_dates[-1], grid_df)
    else:
        imerg_df = pd.DataFrame(columns=["date", "grid_id", "imerg_rain_mm"])

    merged = gefs_df.merge(chirps_df, on=["date", "grid_id"], how="left")
    merged = merged.merge(imerg_df, on=["date", "grid_id"], how="left")
    merged = merged.merge(grid_df[["grid_id", "site", "latitude"]], on="grid_id", how="left")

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

    doy = pd.to_datetime(merged["date"]).dt.dayofyear.values
    merged["ET0"] = hargreaves_samani_et0(
        merged["Tmax"].values,
        merged["Tmin"].values,
        merged["latitude"].values,
        doy,
    )

    cols = ["date", "site", "grid_id", "rain_mm", "ET0", "Tmax", "Tmin", "rain_source"]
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
