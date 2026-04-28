-- Jalankan sekali di server prod:
-- psql -U <user> -d onlineorder -f migrations/001_create_forecast_schema.sql

CREATE SCHEMA IF NOT EXISTS forecast;

-- Hasil forecast harian per SKU per toko (long format, queryable dari Next.js)
CREATE TABLE IF NOT EXISTS forecast.daily_forecast (
    id                SERIAL       PRIMARY KEY,
    run_date          DATE         NOT NULL,
    str_cd            VARCHAR(20)  NOT NULL,
    prod_cd           VARCHAR(50)  NOT NULL,
    prod_nm           VARCHAR(200),
    kategori          VARCHAR(100),
    stk_qty           NUMERIC,
    sale_prc          NUMERIC,
    stock_status      VARCHAR(20),
    forecast_date     DATE         NOT NULL,
    yhat              INTEGER      NOT NULL DEFAULT 0,
    total_7d          INTEGER,
    potential_revenue NUMERIC,
    created_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_daily_forecast UNIQUE (run_date, str_cd, prod_cd, forecast_date)
);

CREATE INDEX IF NOT EXISTS idx_df_run_date     ON forecast.daily_forecast (run_date);
CREATE INDEX IF NOT EXISTS idx_df_str_cd       ON forecast.daily_forecast (run_date, str_cd);
CREATE INDEX IF NOT EXISTS idx_df_stock_status ON forecast.daily_forecast (run_date, stock_status);

-- Hasil backtest akurasi model (weekly)
CREATE TABLE IF NOT EXISTS forecast.backtest_results (
    id          SERIAL      PRIMARY KEY,
    run_date    DATE        NOT NULL,
    store_id    VARCHAR(20) NOT NULL,
    prod_cd     VARCHAR(50) NOT NULL,
    smape       NUMERIC,
    mae         NUMERIC,
    grade       VARCHAR(10),
    created_at  TIMESTAMP   NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_backtest UNIQUE (run_date, store_id, prod_cd)
);

CREATE INDEX IF NOT EXISTS idx_bt_run_date ON forecast.backtest_results (run_date);
CREATE INDEX IF NOT EXISTS idx_bt_grade    ON forecast.backtest_results (run_date, grade);

-- Health check pipeline harian
CREATE TABLE IF NOT EXISTS forecast.pipeline_runs (
    id               SERIAL      PRIMARY KEY,
    run_date         DATE        NOT NULL,
    run_type         VARCHAR(20) NOT NULL DEFAULT 'daily',
    status           VARCHAR(20) NOT NULL DEFAULT 'running',
    total_stores     INTEGER,
    total_skus       INTEGER,
    duration_seconds NUMERIC,
    notes            TEXT,
    created_at       TIMESTAMP   NOT NULL DEFAULT NOW()
);
