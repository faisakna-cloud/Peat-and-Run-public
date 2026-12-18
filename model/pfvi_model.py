"""Port model Peat Fire Vulnerability Index (PFVI) dari mellygsln/peatfr (Taufik et al. 2022)."""
import numpy as np
import pandas as pd

# Parameter terkalibrasi dari dataset historis Pulang Pisau (2001-2019)
DEFAULT_WTF_PARAMS = {
    "a_h": 5.67,
    "b_h": 0.116128,
    "n": 1.240014,
    "alpha": 0.427387,
}


def classify_pfvi(val: float) -> str:
    """Klasifikasi tingkat kerawanan kebakaran gambut berdasarkan nilai PFVI (0-300)."""
    if val <= 75.0:
        return "Rendah"
    if val <= 150.0:
        return "Sedang"
    if val <= 225.0:
        return "Tinggi"
    return "Ekstrem"


def calc_df(pfvi_prev: float, tmax_c: float, r0_mm: float, dt: float = 1.0) -> float:
    """Drought Factor (DF) berbasis Keetch-Byram pada skala 0-300."""
    q = max(0.0, min(float(pfvi_prev), 300.0))
    numerator = 0.4982 * np.exp(0.0905 * float(tmax_c) + 1.6096) - 4.268
    denominator = 1.0 + 10.88 * np.exp(-0.00173582677165354 * float(r0_mm))
    return float((300.0 - q) * numerator * dt * 1e-3 / denominator)


def calc_rf(rain_mm: float, prev_rain_mm: float | None) -> float:
    """Curah hujan efektif (RF) dengan intersepsi kanopi 5.1 mm saat awal hari hujan."""
    rf = max(0.0, float(rain_mm))
    if rf <= 5.1:
        return 0.0
    if prev_rain_mm is None or np.isnan(prev_rain_mm) or float(prev_rain_mm) <= 5.1:
        return rf - 5.1
    return rf


def calc_wtf(
    wtd_m: float,
    a_h: float = DEFAULT_WTF_PARAMS["a_h"],
    b_h: float = DEFAULT_WTF_PARAMS["b_h"],
    n: float = DEFAULT_WTF_PARAMS["n"],
    alpha: float = DEFAULT_WTF_PARAMS["alpha"],
) -> float:
    """Water Table Factor (WTF) berbasis kurva van Genuchten dari kedalaman TMAT."""
    h = 0.0 if float(wtd_m) > 0.0 else -float(wtd_m)
    m = 1.0 - 1.0 / n
    theta = (1.0 + (h / alpha) ** n) ** (-m)
    return float(a_h - b_h * ((1.0 - theta) * 300.0))


def simulate_pfvi(
    data: pd.DataFrame,
    r0_mm: float,
    pfvi_awal: float = 0.0,
    prev_rain_mm: float | None = None,
    wtf_params: dict | None = None,
    dt: float = 1.0,
) -> pd.DataFrame:
    """Hitung deret harian PFVI dari DataFrame berkolom date, rain_mm, Tmax, WTD."""
    required = {"date", "rain_mm", "Tmax", "WTD"}
    if not required.issubset(data.columns):
        raise ValueError(f"Kolom wajib PFVI: {sorted(required)}")

    params = {**DEFAULT_WTF_PARAMS, **(wtf_params or {})}
    df = data.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)

    if df["date"].duplicated().any():
        raise ValueError("Tanggal duplikat pada input PFVI")
    if (df["date"].diff().dropna() != pd.Timedelta(days=1)).any():
        raise ValueError("Input PFVI harus harian kontinu")

    n_rows = len(df)
    rf_arr = np.empty(n_rows, dtype=float)
    df_arr = np.empty(n_rows, dtype=float)
    wtf_arr = np.empty(n_rows, dtype=float)
    pfvi_arr = np.empty(n_rows, dtype=float)
    kelas_arr = []

    q_curr = max(0.0, min(float(pfvi_awal), 300.0))
    rain_prev = prev_rain_mm

    for i, row in df.iterrows():
        rain_cur = float(row["rain_mm"])
        tmax_cur = float(row["Tmax"])
        wtd_cur = float(row["WTD"])

        df_val = calc_df(q_curr, tmax_cur, r0_mm, dt=dt)
        rf_val = calc_rf(rain_cur, rain_prev)
        wtf_val = calc_wtf(wtd_cur, **params)
        q_next = max(0.0, min(300.0, q_curr + df_val - rf_val - wtf_val))

        rf_arr[i] = rf_val
        df_arr[i] = df_val
        wtf_arr[i] = wtf_val
        pfvi_arr[i] = q_next
        kelas_arr.append(classify_pfvi(q_next))

        q_curr = q_next
        rain_prev = rain_cur

    out = df.copy()
    out["R0"] = float(r0_mm)
    out["RF"] = rf_arr
    out["WTF"] = wtf_arr
    out["DF"] = df_arr
    out["PFVI"] = pfvi_arr
    out["kelas_PFVI"] = kelas_arr
    return out
