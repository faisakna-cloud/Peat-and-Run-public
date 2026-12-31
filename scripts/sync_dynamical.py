"""Pipeline sinkronisasi harian near real-time (2020-sekarang) ke Supabase & cache lokal.

Alur kerja:
1. Membaca parameter model TMAT terkalibrasi dari config/parameters.csv.
2. Menentukan tanggal terakhir & kondisi awal (WTD, PFVI, CH, R0) tiap grid:
   - Dari Supabase (jika env SUPABASE_URL & SUPABASE_SERVICE_ROLE_KEY terpasang), atau
   - Dari DATA/Realtime_TMAT_PFVI.parquet / dataset historis 2001-2019.
3. Menarik data cuaca harian dari dynamical.org (CHIRPS v3 / IMERG Late) & Open-Meteo (ERA5-Land / ECMWF IFS) via fetch_dynamical.py.
4. Menjalankan model/tmat_model.py (simulate_daily) dan model/pfvi_model.py (simulate_pfvi).
5. Mengunggah (upsert) hasil ke Supabase dan/atau menyimpan ke DATA/Realtime_TMAT_PFVI.parquet.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

from model.fetch_dynamical import (
    fetch_daily_weather_for_grids,
    get_latest_collection_date,
    get_open_meteo_era5_land_latest_date,
)
from model.pfvi_model import simulate_pfvi
from model.tmat_model import simulate_daily

DATA_DIR = BASE_DIR / "DATA"
PARAMS_CSV = BASE_DIR / "config" / "parameters.csv"
HIST_TMAT = DATA_DIR / "TMAT_Harian_Pulang_Pisau_2001_2019.parquet"
HIST_PFVI = DATA_DIR / "PFVI_Harian_Pulang_Pisau_2001_2019.parquet"
REALTIME_PARQUET = DATA_DIR / "Realtime_TMAT_PFVI.parquet"


def load_tmat_params(params_path: Path = PARAMS_CSV) -> dict[str, dict[str, float]]:
    if not params_path.exists():
        raise FileNotFoundError(
            f"Parameter terkalibrasi tidak ditemukan di {params_path}. "
            "Siapkan config/parameters.csv sebelum menjalankan sinkronisasi."
        )
    df = pd.read_csv(params_path)
    out: dict[str, dict[str, float]] = {}
    for _, row in df.iterrows():
        out[str(row["site"]).strip()] = {
            "Sy": float(row["Sy"]),
            "WF_below": float(row["WF_below"]),
            "WF_above": float(row["WF_above"]),
        }
    return out


def _determine_rewind_start(eff_start: str, fb_pairs: list[tuple[str, str]]) -> str:
    """Mundurkan eff_start ke tanggal fallback tertua bila sumber resmi sudah rilis."""
    if not fb_pairs:
        return eff_start

    rain_fb = [dt for src, dt in fb_pairs if dt and src in ("imerg_late", "noaa_gefs_fallback")]
    gefs_fb = [dt for src, dt in fb_pairs if dt and src == "noaa_gefs_fallback"]
    temp_fb = [dt for src, dt in fb_pairs if dt and src.startswith("chirps_v3_")]

    if rain_fb:
        rain_min = min(rain_fb)
        chirps_last = get_latest_collection_date("ucsb-chc-chirps-analysis-preliminary")
        if rain_min <= chirps_last:
            eff_start = min(eff_start, rain_min)
        elif gefs_fb:
            imerg_last = get_latest_collection_date("nasa-imerg-analysis-late")
            gefs_min = min(gefs_fb)
            if gefs_min <= imerg_last:
                eff_start = min(eff_start, gefs_min)

    if temp_fb:
        temp_min = min(temp_fb)
        era5_last = get_open_meteo_era5_land_latest_date()
        if temp_min <= era5_last:
            eff_start = min(eff_start, temp_min)

    return eff_start


def _resolve_local_sync_window(start_date: str | None) -> tuple[str, str]:
    """Menentukan tanggal terakhir lokal dan eff_start (termasuk deteksi backfill CHIRPS/ERA5-Land)."""
    import duckdb

    con = duckdb.connect()
    if REALTIME_PARQUET.exists():
        rt_path = REALTIME_PARQUET.as_posix()
        last_dt = con.execute(f"SELECT MAX(tanggal) FROM '{rt_path}'").fetchone()[0]
        if last_dt is not None:
            last_str = pd.Timestamp(last_dt).strftime("%Y-%m-%d")
            if start_date:
                return last_str, start_date

            next_day = (pd.Timestamp(last_str) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            lookback = (pd.Timestamp(last_str) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
            fb_rows = con.execute(f"""
                SELECT source, MIN(strftime(CAST(tanggal AS DATE), '%Y-%m-%d')) AS min_dt
                FROM '{rt_path}'
                WHERE CAST(tanggal AS DATE) >= DATE '{lookback}'
                  AND source <> 'chirps_v3'
                GROUP BY source
            """).fetchall()
            eff_start = _determine_rewind_start(next_day, [(str(r[0]), str(r[1])) for r in fb_rows if r[1]])
            return last_str, eff_start

    if not HIST_TMAT.exists() or not HIST_PFVI.exists():
        raise FileNotFoundError("Dataset historis Parquet di DATA/ tidak ditemukan.")

    t_path = HIST_TMAT.as_posix()
    last_dt = con.execute(f"SELECT MAX(tanggal) FROM '{t_path}'").fetchone()[0]
    last_str = pd.Timestamp(last_dt).strftime("%Y-%m-%d")
    eff_start = start_date or (pd.Timestamp(last_str) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    return last_str, eff_start


def _get_local_initial_state(anchor_date: str) -> pd.DataFrame:
    """Mengambil state tiap grid tepat pada tanggal anchor (eff_start - 1 hari)."""
    import duckdb

    con = duckdb.connect()
    if anchor_date > "2019-12-31":
        if not REALTIME_PARQUET.exists():
            raise FileNotFoundError(
                f"State kondisi awal untuk tanggal anchor {anchor_date} tidak ditemukan karena {REALTIME_PARQUET} belum ada."
            )
        rt_path = REALTIME_PARQUET.as_posix()
        state = con.execute(f"""
            SELECT grid_id, kelas_gambut, WTD AS wtd_last, PFVI AS pfvi_last,
                   CH AS ch_last, R0 AS r0
            FROM '{rt_path}'
            WHERE CAST(tanggal AS DATE) = DATE '{anchor_date}'
        """).df()
        if state.empty:
            raise RuntimeError(
                f"State kondisi awal untuk tanggal anchor {anchor_date} tidak ditemukan di {REALTIME_PARQUET}."
            )
        return state

    if not HIST_TMAT.exists() or not HIST_PFVI.exists():
        raise FileNotFoundError("Dataset historis Parquet di DATA/ tidak ditemukan.")

    t_path = HIST_TMAT.as_posix()
    p_path = HIST_PFVI.as_posix()
    state = con.execute(f"""
        SELECT t.grid_id,
               t.kelas_gambut,
               t.WTD AS wtd_last,
               p.PFVI AS pfvi_last,
               t.CH AS ch_last,
               p.R0 AS r0
        FROM '{t_path}' t
        INNER JOIN '{p_path}' p
            ON t.grid_id = p.grid_id AND t.tanggal = CAST(p.tanggal AS DATE)
        WHERE t.tanggal = DATE '{anchor_date}'
    """).df()
    if state.empty:
        raise RuntimeError(
            f"State kondisi awal untuk tanggal anchor {anchor_date} tidak ditemukan di dataset historis."
        )
    return state


def _resolve_supabase_sync_window(
    supabase_url: str,
    service_key: str,
    start_date: str | None,
) -> tuple[str, str, dict[str, dict], dict[str, int]]:
    import httpx

    base = supabase_url.rstrip("/")
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    with httpx.Client(timeout=30.0) as client:
        g_res = client.get(
            f"{base}/rest/v1/peat_grids?select=idx,grid_id,kelas_gambut,r0&limit=1000",
            headers=headers,
        )
        g_res.raise_for_status()
        grids = g_res.json()
        if not grids:
            raise RuntimeError("Tabel peat_grids di Supabase masih kosong. Jalankan upload_to_supabase.py terlebih dahulu.")

        idx_to_grid = {g["idx"]: g for g in grids}
        grid_idx_map = {g["grid_id"]: g["idx"] for g in grids}

        d_res = client.get(
            f"{base}/rest/v1/peat_daily?select=tanggal&order=tanggal.desc&limit=1",
            headers=headers,
        )
        d_res.raise_for_status()
        latest_rows = d_res.json()
        if not latest_rows:
            raise RuntimeError("Tabel peat_daily di Supabase masih kosong. Upload data historis terlebih dahulu.")

        last_str = latest_rows[0]["tanggal"]
        if start_date:
            return last_str, start_date, idx_to_grid, grid_idx_map

        eff_start = (pd.Timestamp(last_str) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        lookback = (pd.Timestamp(last_str) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
        sample_idx = min(idx_to_grid.keys())
        fb_res = client.get(
            f"{base}/rest/v1/peat_daily",
            params=[
                ("grid_idx", f"eq.{sample_idx}"),
                ("tanggal", f"gte.{lookback}"),
                ("source", "neq.chirps_v3"),
                ("source", "neq.historical"),
                ("select", "tanggal,source"),
                ("order", "tanggal.asc"),
                ("limit", "100"),
            ],
            headers=headers,
        )
        fb_res.raise_for_status()
        fb_rows = fb_res.json()
        fb_pairs: dict[str, str] = {}
        for row in fb_rows:
            src = str(row.get("source") or "")
            dt_val = row.get("tanggal")
            if src and dt_val and src not in fb_pairs:
                fb_pairs[src] = str(dt_val)
        eff_start = _determine_rewind_start(eff_start, list(fb_pairs.items()))

        return last_str, eff_start, idx_to_grid, grid_idx_map


def _get_supabase_initial_state(
    supabase_url: str,
    service_key: str,
    anchor_date: str,
    idx_to_grid: dict[str, dict],
) -> pd.DataFrame:
    """Mengambil state tiap grid di Supabase tepat pada anchor_date (eff_start - 1 hari)."""
    import httpx

    base = supabase_url.rstrip("/")
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    with httpx.Client(timeout=30.0) as client:
        s_res = client.get(
            f"{base}/rest/v1/peat_daily?tanggal=eq.{anchor_date}&select=grid_idx,wtd,pfvi,ch&limit=1000",
            headers=headers,
        )
        s_res.raise_for_status()
        rows = s_res.json()
        if not rows:
            raise RuntimeError(
                f"State kondisi awal untuk tanggal anchor {anchor_date} tidak ditemukan di Supabase peat_daily."
            )

        state_rows = []
        for row in rows:
            meta = idx_to_grid.get(row["grid_idx"])
            if not meta:
                continue
            state_rows.append({
                "grid_id": meta["grid_id"],
                "kelas_gambut": meta["kelas_gambut"] or "DF",
                "wtd_last": float(row["wtd"]) if row["wtd"] is not None else -0.35,
                "pfvi_last": float(row["pfvi"]) if row["pfvi"] is not None else 0.0,
                "ch_last": float(row["ch"]) if row["ch"] is not None else 0.0,
                "r0": float(meta["r0"]) if meta["r0"] is not None else 2600.0,
            })
        return pd.DataFrame(state_rows)


def _upsert_supabase_daily(
    df: pd.DataFrame,
    supabase_url: str,
    service_key: str,
    grid_idx_map: dict[str, int],
    batch_size: int = 1000,
) -> int:
    import httpx

    base = supabase_url.rstrip("/")
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }
    endpoint = f"{base}/rest/v1/peat_daily?on_conflict=tanggal,grid_idx"

    work = df.copy()
    work["grid_idx"] = work["grid_id"].map(grid_idx_map)
    work = work.dropna(subset=["grid_idx"]).copy()
    work["grid_idx"] = work["grid_idx"].astype(int)

    records = [
        {
            "grid_idx": int(r.grid_idx),
            "tanggal": str(r.tanggal),
            "ch": round(float(r.CH), 4),
            "et0": round(float(r.ET0), 4),
            "wtd": round(float(r.WTD), 5),
            "et_wf": round(float(r.ET_WF), 4),
            "tmax": round(float(r.Tmax), 2),
            "pfvi": round(float(r.PFVI), 3),
            "kelas_pfvi": str(r.kelas_PFVI),
            "source": str(r.source),
        }
        for r in work.itertuples(index=False)
    ]

    with httpx.Client(timeout=60.0) as client:
        for i in range(0, len(records), batch_size):
            r = client.post(endpoint, headers=headers, json=records[i : i + batch_size])
            r.raise_for_status()
    return len(records)


def _save_local_realtime(df: pd.DataFrame) -> Path:
    if REALTIME_PARQUET.exists():
        existing = pd.read_parquet(REALTIME_PARQUET)
        existing["tanggal"] = pd.to_datetime(existing["tanggal"]).dt.strftime("%Y-%m-%d")
        combined = pd.concat([existing, df], ignore_index=True)
        combined = combined.drop_duplicates(subset=["grid_id", "tanggal"], keep="last")
    else:
        combined = df.copy()

    combined = combined.sort_values(["tanggal", "grid_id"]).reset_index(drop=True)
    REALTIME_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    combined.to_parquet(REALTIME_PARQUET, index=False)
    return REALTIME_PARQUET


def run_sync(
    start_date: str | None = None,
    end_date: str | None = None,
    chunk_days: int = 180,
    local_only: bool = False,
) -> dict:
    tmat_params = load_tmat_params()
    supabase_url = "" if local_only else os.environ.get("SUPABASE_URL", "").strip()
    service_key = "" if local_only else (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        or os.environ.get("SUPABASE_KEY", "").strip()
    )

    use_supabase = bool(supabase_url and service_key)
    grid_idx_map: dict[str, int] = {}

    if use_supabase:
        last_str, eff_start, idx_to_grid, grid_idx_map = _resolve_supabase_sync_window(
            supabase_url, service_key, start_date
        )
    else:
        last_str, eff_start = _resolve_local_sync_window(start_date)

    eff_end = end_date or date.today().strftime("%Y-%m-%d")

    if eff_start > eff_end:
        msg = f"Data sudah mutakhir hingga {last_str}. Tidak ada hari baru untuk disinkronkan."
        print(msg)
        return {"status": "up_to_date", "last_date": last_str, "rows_synced": 0, "message": msg}

    anchor_date = (pd.Timestamp(eff_start) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    if use_supabase:
        state_df = _get_supabase_initial_state(supabase_url, service_key, anchor_date, idx_to_grid)
    else:
        state_df = _get_local_initial_state(anchor_date)

    state_map = {
        str(r["grid_id"]): {
            "kelas": str(r["kelas_gambut"] or "DF").strip(),
            "wtd": float(r["wtd_last"]),
            "pfvi": float(r["pfvi_last"]),
            "ch": float(r["ch_last"]),
            "r0": float(r["r0"]),
        }
        for _, r in state_df.iterrows()
    }

    print(
        f"Menyinkronkan data dari {eff_start} s.d. {eff_end} "
        f"(anchor state: {anchor_date}, mode={'Supabase' if use_supabase else 'Parquet Lokal'})..."
    )

    cur_start = pd.Timestamp(eff_start)
    final_end = pd.Timestamp(eff_end)
    total_rows = 0
    latest_synced_date = last_str

    while cur_start <= final_end:
        cur_end = min(final_end, cur_start + pd.Timedelta(days=chunk_days - 1))
        s_str = cur_start.strftime("%Y-%m-%d")
        e_str = cur_end.strftime("%Y-%m-%d")

        weather_df = fetch_daily_weather_for_grids(s_str, e_str)
        if weather_df.empty:
            print(f"  Chunk {s_str}..{e_str}: tidak ada data baru dari dynamical.org.")
            break

        all_results = []
        for gid, g_weather in weather_df.groupby("grid_id"):
            st = state_map.get(gid, {"kelas": "DF", "wtd": -0.35, "pfvi": 0.0, "ch": 0.0, "r0": 2600.0})
            kelas = st["kelas"] if st["kelas"] in tmat_params else "DF"
            params = tmat_params[kelas]

            tmat_in = g_weather[["date", "rain_mm", "ET0"]].copy()
            tmat_out = simulate_daily(tmat_in, params, wtd_awal=st["wtd"])

            pfvi_in = pd.DataFrame({
                "date": tmat_out["date"],
                "rain_mm": tmat_out["rain_mm"],
                "Tmax": g_weather["Tmax"].values,
                "WTD": tmat_out["tmat_m"].values,
            })
            pfvi_out = simulate_pfvi(
                pfvi_in,
                r0_mm=st["r0"],
                pfvi_awal=st["pfvi"],
                prev_rain_mm=st["ch"],
            )

            rain_src = g_weather["rain_source"].astype(str).values
            if "temp_source" in g_weather.columns:
                temp_src = g_weather["temp_source"].astype(str).values
                eff_src = np.where(
                    (rain_src == "chirps_v3") & (temp_src != "era5_land"),
                    "chirps_v3_" + temp_src,
                    rain_src,
                )
            else:
                eff_src = rain_src

            res = pd.DataFrame({
                "grid_id": gid,
                "kelas_gambut": kelas,
                "tanggal": pd.to_datetime(tmat_out["date"]).dt.strftime("%Y-%m-%d"),
                "CH": tmat_out["rain_mm"].values,
                "ET0": tmat_out["ET0"].values,
                "WTD": tmat_out["tmat_m"].values,
                "ET_WF": tmat_out["ET_WF"].values,
                "Tmax": g_weather["Tmax"].values,
                "R0": pfvi_out["R0"].values,
                "RF": pfvi_out["RF"].values,
                "WTF": pfvi_out["WTF"].values,
                "DF": pfvi_out["DF"].values,
                "PFVI": pfvi_out["PFVI"].values,
                "kelas_PFVI": pfvi_out["kelas_PFVI"].values,
                "source": eff_src,
            })
            all_results.append(res)

            # Perbarui state terakhir untuk chunk berikutnya
            state_map[gid] = {
                "kelas": kelas,
                "wtd": float(res["WTD"].iloc[-1]),
                "pfvi": float(res["PFVI"].iloc[-1]),
                "ch": float(res["CH"].iloc[-1]),
                "r0": st["r0"],
            }

        chunk_df = pd.concat(all_results, ignore_index=True)
        if use_supabase:
            n_up = _upsert_supabase_daily(chunk_df, supabase_url, service_key, grid_idx_map)
            print(f"  [Supabase] {s_str}..{e_str}: {n_up} baris di-upsert.")
        if not use_supabase or DATA_DIR.exists():
            out_path = _save_local_realtime(chunk_df)
            print(f"  [Lokal] {s_str}..{e_str}: {len(chunk_df)} baris disimpan ke {out_path.name}.")

        total_rows += len(chunk_df)
        latest_synced_date = str(chunk_df["tanggal"].max())
        cur_start = pd.Timestamp(latest_synced_date) + timedelta(days=1)

    return {
        "status": "synced",
        "start_date": eff_start,
        "latest_date": latest_synced_date,
        "rows_synced": total_rows,
        "target": "supabase" if use_supabase else "local_parquet",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sinkronisasi TMAT & PFVI dari dynamical.org")
    parser.add_argument("--start", help="Override tanggal mulai YYYY-MM-DD")
    parser.add_argument("--end", help="Override tanggal akhir YYYY-MM-DD")
    parser.add_argument("--chunk-days", type=int, default=180)
    parser.add_argument("--local-only", action="store_true", help="Simpan ke Parquet lokal tanpa Supabase")
    args = parser.parse_args()

    summary = run_sync(
        start_date=args.start,
        end_date=args.end,
        chunk_days=args.chunk_days,
        local_only=args.local_only,
    )
    print("Ringkasan Sinkronisasi:", summary)
