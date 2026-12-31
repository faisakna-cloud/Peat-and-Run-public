import pandas as pd
import pytest

from model import fetch_dynamical as fd
from scripts import sync_dynamical as sd


def test_fetch_daily_weather_prioritizes_chirps_then_imerg_and_era5_land(monkeypatch):
    sample_grids = pd.DataFrame({
        "grid_id": ["113.55_-2.80"],
        "site": ["DF"],
        "longitude": [113.55],
        "latitude": [-2.80],
    })
    monkeypatch.setattr(fd, "load_grid_centroids", lambda *a, **kw: sample_grids)

    monkeypatch.setattr(
        fd,
        "fetch_chirps_daily_rain",
        lambda s, e, g: pd.DataFrame({
            "date": ["2026-12-25"],
            "grid_id": ["113.55_-2.80"],
            "rain_mm": [15.0],
        }),
    )
    monkeypatch.setattr(
        fd,
        "fetch_imerg_late_daily_rain",
        lambda s, e, g: pd.DataFrame({
            "date": ["2026-12-26"],
            "grid_id": ["113.55_-2.80"],
            "imerg_rain_mm": [9.5],
        }),
    )
    monkeypatch.setattr(
        fd,
        "fetch_gefs_daily_weather",
        lambda s, e, g: pd.DataFrame({
            "date": ["2026-12-27"],
            "grid_id": ["113.55_-2.80"],
            "Tmax": [38.0],
            "Tmin": [21.0],
            "gefs_rain_mm": [3.0],
        }),
    )
    monkeypatch.setattr(
        fd,
        "fetch_open_meteo_daily_temp",
        lambda s, e, g: pd.DataFrame({
            "date": ["2026-12-25", "2026-12-26", "2026-12-27"],
            "grid_id": ["113.55_-2.80"] * 3,
            "Tmax": [31.2, 31.8, 32.1],
            "Tmin": [24.1, 24.0, 24.2],
            "temp_source": ["era5_land", "ecmwf_ifs", "ecmwf_ifs"],
        }),
    )

    out = fd.fetch_daily_weather_for_grids("2026-12-25", "2026-12-27")
    by_date = out.set_index("date")
    assert by_date.loc["2026-12-25", "rain_source"] == "chirps_v3"
    assert by_date.loc["2026-12-25", "rain_mm"] == 15.0
    assert by_date.loc["2026-12-25", "temp_source"] == "era5_land"
    assert by_date.loc["2026-12-26", "rain_source"] == "imerg_late"
    assert by_date.loc["2026-12-26", "rain_mm"] == 9.5
    assert by_date.loc["2026-12-26", "temp_source"] == "ecmwf_ifs"
    assert by_date.loc["2026-12-27", "rain_source"] == "noaa_gefs_fallback"
    assert by_date.loc["2026-12-27", "rain_mm"] == 3.0
    assert by_date.loc["2026-12-27", "Tmax"] == 32.1
    assert (by_date["ET0"] < 5.5).all()


def test_sync_uses_anchor_day_minus_one_for_explicit_start(tmp_path, monkeypatch):
    rt_path = tmp_path / "Realtime_TMAT_PFVI.parquet"
    df_seed = pd.DataFrame({
        "grid_id": ["113.55_-2.80", "113.55_-2.80", "113.55_-2.80"],
        "kelas_gambut": ["DF", "DF", "DF"],
        "tanggal": ["2026-11-30", "2026-12-01", "2026-12-02"],
        "CH": [10.0, 0.0, 0.0],
        "ET0": [4.0, 4.0, 4.0],
        "WTD": [-0.20, -0.90, -1.50],  # sengaja sangat beda dari 2026-11-30!
        "ET_WF": [4.653, 4.653, 4.653],
        "Tmax": [32.0, 32.0, 32.0],
        "R0": [2600.0, 2600.0, 2600.0],
        "RF": [4.9, 0.0, 0.0],
        "WTF": [0.0, 0.0, 0.0],
        "DF": [1.0, 1.0, 1.0],
        "PFVI": [40.0, 120.0, 200.0],
        "kelas_PFVI": ["Rendah", "Sedang", "Tinggi"],
        "source": ["chirps_v3", "imerg_late", "imerg_late"],
    })
    df_seed.to_parquet(rt_path, index=False)

    monkeypatch.setattr(sd, "REALTIME_PARQUET", rt_path)
    monkeypatch.setattr(sd, "DATA_DIR", tmp_path)
    monkeypatch.setattr(
        sd,
        "fetch_daily_weather_for_grids",
        lambda s, e: pd.DataFrame({
            "date": ["2026-12-01", "2026-12-02"],
            "site": ["DF", "DF"],
            "grid_id": ["113.55_-2.80", "113.55_-2.80"],
            "rain_mm": [10.0, 10.0],
            "ET0": [4.0, 4.0],
            "Tmax": [32.0, 32.0],
            "Tmin": [24.0, 24.0],
            "rain_source": ["chirps_v3", "chirps_v3"],
        }),
    )

    summary = sd.run_sync(start_date="2026-12-01", end_date="2026-12-02", local_only=True)
    assert summary["status"] == "synced"

    updated = pd.read_parquet(rt_path)
    dec1 = updated[updated["tanggal"] == "2026-12-01"].iloc[0]
    # Harus dihitung dari WTD 2026-11-30 (-0.20), BUKAN 2026-12-02 (-1.50)!
    assert dec1["WTD"] > -0.25
    assert dec1["source"] == "chirps_v3"


def test_sync_auto_rewinds_to_overwrite_imerg_when_chirps_updates(tmp_path, monkeypatch):
    rt_path = tmp_path / "Realtime_TMAT_PFVI.parquet"
    df_seed = pd.DataFrame({
        "grid_id": ["113.55_-2.80"] * 3,
        "kelas_gambut": ["DF"] * 3,
        "tanggal": ["2026-12-25", "2026-12-26", "2026-12-27"],
        "CH": [8.0, 1.0, 1.0],
        "ET0": [4.0, 4.0, 4.0],
        "WTD": [-0.30, -0.35, -0.40],
        "ET_WF": [4.653, 4.653, 4.653],
        "Tmax": [32.0, 32.0, 32.0],
        "R0": [2600.0, 2600.0, 2600.0],
        "RF": [2.9, 0.0, 0.0],
        "WTF": [0.0, 0.0, 0.0],
        "DF": [1.0, 1.0, 1.0],
        "PFVI": [50.0, 55.0, 60.0],
        "kelas_PFVI": ["Rendah"] * 3,
        "source": ["chirps_v3", "imerg_late", "imerg_late"],
    })
    df_seed.to_parquet(rt_path, index=False)

    monkeypatch.setattr(sd, "REALTIME_PARQUET", rt_path)
    monkeypatch.setattr(sd, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sd, "get_latest_collection_date", lambda cid: "2026-12-27")

    captured = {}

    def fake_fetch(s, e):
        captured["start"] = s
        captured["end"] = e
        return pd.DataFrame({
            "date": ["2026-12-26", "2026-12-27", "2026-12-28"],
            "site": ["DF"] * 3,
            "grid_id": ["113.55_-2.80"] * 3,
            "rain_mm": [20.0, 18.0, 6.0],
            "ET0": [4.0, 4.0, 4.0],
            "Tmax": [32.0, 32.0, 32.0],
            "Tmin": [24.0, 24.0, 24.0],
            "rain_source": ["chirps_v3", "chirps_v3", "imerg_late"],
        })

    monkeypatch.setattr(sd, "fetch_daily_weather_for_grids", fake_fetch)

    summary = sd.run_sync(end_date="2026-12-28", local_only=True)
    assert summary["status"] == "synced"
    assert captured["start"] == "2026-12-26"

    updated = pd.read_parquet(rt_path).set_index("tanggal")
    assert updated.loc["2026-12-26", "source"] == "chirps_v3"
    assert updated.loc["2026-12-26", "CH"] == 20.0
    assert updated.loc["2026-12-28", "source"] == "imerg_late"


def test_sync_rewinds_for_ecmwf_ifs_temp_when_era5_land_catches_up(tmp_path, monkeypatch):
    rt_path = tmp_path / "Realtime_TMAT_PFVI.parquet"
    df_seed = pd.DataFrame({
        "grid_id": ["113.55_-2.80"] * 2,
        "kelas_gambut": ["DF"] * 2,
        "tanggal": ["2026-12-25", "2026-12-26"],
        "CH": [8.0, 12.0],
        "ET0": [4.0, 4.3],
        "WTD": [-0.30, -0.32],
        "ET_WF": [4.653, 4.653],
        "Tmax": [31.5, 32.0],
        "R0": [2600.0, 2600.0],
        "RF": [2.9, 6.9],
        "WTF": [0.0, 0.0],
        "DF": [1.0, 1.0],
        "PFVI": [50.0, 42.0],
        "kelas_PFVI": ["Rendah"] * 2,
        "source": ["chirps_v3", "chirps_v3_ecmwf_ifs"],
    })
    df_seed.to_parquet(rt_path, index=False)

    monkeypatch.setattr(sd, "REALTIME_PARQUET", rt_path)
    monkeypatch.setattr(sd, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sd, "get_open_meteo_era5_land_latest_date", lambda: "2026-12-26")

    captured = {}

    def fake_fetch(s, e):
        captured["start"] = s
        return pd.DataFrame({
            "date": ["2026-12-26"],
            "site": ["DF"],
            "grid_id": ["113.55_-2.80"],
            "rain_mm": [12.0],
            "ET0": [4.0],
            "Tmax": [31.0],
            "Tmin": [24.0],
            "rain_source": ["chirps_v3"],
            "temp_source": ["era5_land"],
        })

    monkeypatch.setattr(sd, "fetch_daily_weather_for_grids", fake_fetch)

    summary = sd.run_sync(end_date="2026-12-26", local_only=True)
    assert summary["status"] == "synced"
    assert captured["start"] == "2026-12-26"
    updated = pd.read_parquet(rt_path).set_index("tanggal")
    assert updated.loc["2026-12-26", "source"] == "chirps_v3"
