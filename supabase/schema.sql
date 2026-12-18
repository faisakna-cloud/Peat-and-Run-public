-- Skema Database Supabase (PostgreSQL) untuk RAWAT GAMBUT / PeatGuard
-- Dioptimalkan agar seluruh data historis (2001-2019) + data near real-time (2020-sekarang)
-- muat dengan nyaman di batas 500 MB Supabase Free Tier.

CREATE TABLE IF NOT EXISTS public.peat_grids (
    idx SMALLINT UNIQUE NOT NULL,
    grid_id TEXT PRIMARY KEY,
    kelas_gambut TEXT,
    longitude REAL NOT NULL,
    latitude REAL NOT NULL,
    r0 REAL NOT NULL DEFAULT 2600.0
);

CREATE TABLE IF NOT EXISTS public.peat_daily (
    grid_idx SMALLINT NOT NULL REFERENCES public.peat_grids(idx) ON DELETE CASCADE,
    tanggal DATE NOT NULL,
    ch REAL,
    et0 REAL,
    wtd REAL,
    et_wf REAL,
    tmax REAL,
    pfvi REAL,
    kelas_pfvi TEXT,
    source TEXT NOT NULL DEFAULT 'historical',
    PRIMARY KEY (tanggal, grid_idx)
);

CREATE INDEX IF NOT EXISTS idx_peat_daily_grid_date
    ON public.peat_daily (grid_idx, tanggal);

CREATE TABLE IF NOT EXISTS public.peat_spatial_layers (
    layer_key TEXT PRIMARY KEY,
    geojson JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Aktifkan Row Level Security & izinkan baca publik (SELECT) untuk REST API (anon key)
ALTER TABLE public.peat_grids ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.peat_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.peat_spatial_layers ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read peat_grids" ON public.peat_grids;
CREATE POLICY "Public read peat_grids"
    ON public.peat_grids FOR SELECT
    TO anon, authenticated
    USING (true);

DROP POLICY IF EXISTS "Public read peat_daily" ON public.peat_daily;
CREATE POLICY "Public read peat_daily"
    ON public.peat_daily FOR SELECT
    TO anon, authenticated
    USING (true);

DROP POLICY IF EXISTS "Public read peat_spatial_layers" ON public.peat_spatial_layers;
CREATE POLICY "Public read peat_spatial_layers"
    ON public.peat_spatial_layers FOR SELECT
    TO anon, authenticated
    USING (true);
