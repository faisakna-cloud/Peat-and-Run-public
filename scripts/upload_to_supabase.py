"""Skrip migrasi data historis (2001-2019) & layer spasial Pulang Pisau ke Supabase.

Mendukung 2 mode upload untuk tabel peat_daily:
1. Mode Cepat PostgreSQL COPY (rekomendasi untuk 2 juta+ baris):
   Butuh env SUPABASE_DB_URL (connection string Session Pooler dari Dashboard Supabase) + psycopg.
2. Mode Batch REST API:
   Memakai SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY (dapat difilter dengan --start-year / --end-year).
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path

import duckdb
import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "DATA"

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

TMAT_PARQUET = (DATA_DIR / "TMAT_Harian_Pulang_Pisau_2001_2019.parquet").as_posix()
PFVI_PARQUET = (DATA_DIR / "PFVI_Harian_Pulang_Pisau_2001_2019.parquet").as_posix()
GRID_CLIPPED = DATA_DIR / "Grid_Gambut_Pulang_Pisau.geojson"
GRID_BAK = DATA_DIR / "Grid_Gambut_Pulang_Pisau.geojson.bak"
BOUNDARY_PATH = DATA_DIR / "Pulang_Pisau_Boundary.geojson"
ROADS_PATH = DATA_DIR / "Pulang_Pisau_Roads.geojson"
SCHEMA_SQL = BASE_DIR / "supabase" / "schema.sql"


def _rest_headers(service_key: str) -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }


def build_grid_master(con: duckdb.DuckDBPyConnection) -> list[dict]:
    grid_source = GRID_BAK if GRID_BAK.exists() else GRID_CLIPPED
    with open(grid_source, "r", encoding="utf-8") as f:
        fc = json.load(f)

    r0_rows = con.execute(
        f"SELECT grid_id, AVG(R0) AS r0, MAX(kelas_gambut) AS kelas FROM '{PFVI_PARQUET}' GROUP BY grid_id"
    ).fetchall()
    r0_map = {str(gid): (float(r0), kelas) for gid, r0, kelas in r0_rows}

    grids = []
    seen = set()
    for feat in fc.get("features", []):
        props = feat.get("properties", {})
        gid = str(props.get("grid_id"))
        if gid in seen:
            continue
        seen.add(gid)
        r0_val, k_parquet = r0_map.get(gid, (2600.0, None))
        kelas = props.get("kelas_gambut") or k_parquet or "DF"
        grids.append({
            "idx": len(grids) + 1,
            "grid_id": gid,
            "kelas_gambut": str(kelas).strip() if kelas else "DF",
            "longitude": float(props["longitude"]),
            "latitude": float(props["latitude"]),
            "r0": round(r0_val, 3),
        })
    return grids


def upload_metadata_and_layers(
    client: httpx.Client,
    supabase_url: str,
    service_key: str,
    grids: list[dict],
) -> None:
    headers = _rest_headers(service_key)
    base = supabase_url.rstrip("/")

    # 1. Upsert peat_grids (296 rows)
    r = client.post(f"{base}/rest/v1/peat_grids?on_conflict=grid_id", headers=headers, json=grids)
    r.raise_for_status()
    print(f"Uploaded {len(grids)} master grids -> peat_grids")

    # 2. Upsert peat_spatial_layers (3 GeoJSON files)
    layers = []
    for key, path in [("geojson", GRID_CLIPPED), ("boundary", BOUNDARY_PATH), ("roads", ROADS_PATH)]:
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                layers.append({"layer_key": key, "geojson": json.load(f)})
    if layers:
        r2 = client.post(f"{base}/rest/v1/peat_spatial_layers?on_conflict=layer_key", headers=headers, json=layers)
        r2.raise_for_status()
        print(f"Uploaded {len(layers)} spatial layers -> peat_spatial_layers")


def upload_daily_via_copy(
    con: duckdb.DuckDBPyConnection,
    db_url: str,
    grid_idx_map: dict[str, int],
    start_year: int,
    end_year: int,
    init_schema: bool,
) -> None:
    try:
        import psycopg
    except ImportError:
        print("ERROR: Paket 'psycopg' belum terpasang. Install dengan: pip install 'psycopg[binary]'")
        sys.exit(1)

    with psycopg.connect(db_url) as pg:
        with pg.cursor() as cur:
            if init_schema and SCHEMA_SQL.exists():
                cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
                pg.commit()
                print("Schema SQL diterapkan ke Postgres.")

            for year in range(start_year, end_year + 1):
                df = con.execute(f"""
                    SELECT t.grid_id,
                           strftime(t.tanggal, '%Y-%m-%d') AS tanggal,
                           ROUND(t.CH, 4) AS ch,
                           ROUND(t.ET0, 4) AS et0,
                           ROUND(t.WTD, 5) AS wtd,
                           ROUND(t.ET_WF, 4) AS et_wf,
                           ROUND(p.Tmax, 2) AS tmax,
                           ROUND(p.PFVI, 3) AS pfvi,
                           p.kelas_PFVI AS kelas_pfvi
                    FROM '{TMAT_PARQUET}' t
                    INNER JOIN '{PFVI_PARQUET}' p
                        ON t.grid_id = p.grid_id AND t.tanggal = CAST(p.tanggal AS DATE)
                    WHERE EXTRACT(YEAR FROM t.tanggal) = {year}
                """).df()
                if df.empty:
                    continue
                df["grid_idx"] = df["grid_id"].map(grid_idx_map)
                df = df.dropna(subset=["grid_idx"]).copy()
                df["grid_idx"] = df["grid_idx"].astype(int)
                df["source"] = "historical"

                buf = io.StringIO()
                df[["grid_idx", "tanggal", "ch", "et0", "wtd", "et_wf", "tmax", "pfvi", "kelas_pfvi", "source"]].to_csv(
                    buf, index=False, header=False
                )
                buf.seek(0)
                cur.execute("""
                    CREATE TEMP TABLE IF NOT EXISTS _tmp_peat_daily (LIKE public.peat_daily) ON COMMIT DROP
                """)
                with cur.copy(
                    "COPY _tmp_peat_daily (grid_idx, tanggal, ch, et0, wtd, et_wf, tmax, pfvi, kelas_pfvi, source) FROM STDIN WITH (FORMAT csv)"
                ) as copy:
                    copy.write(buf.getvalue())
                cur.execute("""
                    INSERT INTO public.peat_daily (grid_idx, tanggal, ch, et0, wtd, et_wf, tmax, pfvi, kelas_pfvi, source)
                    SELECT grid_idx, tanggal, ch, et0, wtd, et_wf, tmax, pfvi, kelas_pfvi, source FROM _tmp_peat_daily
                    ON CONFLICT (tanggal, grid_idx) DO UPDATE SET
                        ch = EXCLUDED.ch,
                        et0 = EXCLUDED.et0,
                        wtd = EXCLUDED.wtd,
                        et_wf = EXCLUDED.et_wf,
                        tmax = EXCLUDED.tmax,
                        pfvi = EXCLUDED.pfvi,
                        kelas_pfvi = EXCLUDED.kelas_pfvi,
                        source = EXCLUDED.source
                """)
                pg.commit()
                print(f"  [COPY] Tahun {year}: {len(df)} baris selesai.")


def upload_daily_via_rest(
    con: duckdb.DuckDBPyConnection,
    client: httpx.Client,
    supabase_url: str,
    service_key: str,
    grid_idx_map: dict[str, int],
    start_year: int,
    end_year: int,
    batch_size: int = 1000,
) -> None:
    headers = _rest_headers(service_key)
    endpoint = f"{supabase_url.rstrip('/')}/rest/v1/peat_daily?on_conflict=tanggal,grid_idx"

    for year in range(start_year, end_year + 1):
        df = con.execute(f"""
            SELECT t.grid_id,
                   strftime(t.tanggal, '%Y-%m-%d') AS tanggal,
                   ROUND(t.CH, 4) AS ch,
                   ROUND(t.ET0, 4) AS et0,
                   ROUND(t.WTD, 5) AS wtd,
                   ROUND(t.ET_WF, 4) AS et_wf,
                   ROUND(p.Tmax, 2) AS tmax,
                   ROUND(p.PFVI, 3) AS pfvi,
                   p.kelas_PFVI AS kelas_pfvi
            FROM '{TMAT_PARQUET}' t
            INNER JOIN '{PFVI_PARQUET}' p
                ON t.grid_id = p.grid_id AND t.tanggal = CAST(p.tanggal AS DATE)
            WHERE EXTRACT(YEAR FROM t.tanggal) = {year}
        """).df()
        if df.empty:
            continue
        df["grid_idx"] = df["grid_id"].map(grid_idx_map)
        df = df.dropna(subset=["grid_idx"]).copy()
        df["grid_idx"] = df["grid_idx"].astype(int)
        df["source"] = "historical"

        records = df[
            ["grid_idx", "tanggal", "ch", "et0", "wtd", "et_wf", "tmax", "pfvi", "kelas_pfvi", "source"]
        ].to_dict(orient="records")

        for i in range(0, len(records), batch_size):
            chunk = records[i : i + batch_size]
            r = client.post(endpoint, headers=headers, json=chunk)
            r.raise_for_status()
        print(f"  [REST] Tahun {year}: {len(records)} baris selesai.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload data historis Pulang Pisau ke Supabase")
    parser.add_argument("--start-year", type=int, default=2001)
    parser.add_argument("--end-year", type=int, default=2019)
    parser.add_argument("--layers-only", action="store_true", help="Hanya upload peat_grids dan peat_spatial_layers")
    parser.add_argument("--init-schema", action="store_true", help="Jalankan supabase/schema.sql (khusus mode --db-url)")
    parser.add_argument("--db-url", default=os.environ.get("SUPABASE_DB_URL", ""), help="Postgres URI untuk COPY cepat")
    args = parser.parse_args()

    supabase_url = os.environ.get("SUPABASE_URL", "").strip()
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip() or os.environ.get("SUPABASE_KEY", "").strip()

    if not supabase_url or not service_key:
        print("ERROR: Set env SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY terlebih dahulu.")
        sys.exit(1)

    con = duckdb.connect()
    grids = build_grid_master(con)
    grid_idx_map = {g["grid_id"]: g["idx"] for g in grids}

    with httpx.Client(timeout=60.0) as client:
        upload_metadata_and_layers(client, supabase_url, service_key, grids)

        if args.layers_only:
            return

        if args.db_url:
            upload_daily_via_copy(con, args.db_url, grid_idx_map, args.start_year, args.end_year, args.init_schema)
        else:
            upload_daily_via_rest(con, client, supabase_url, service_key, grid_idx_map, args.start_year, args.end_year)


if __name__ == "__main__":
    main()
