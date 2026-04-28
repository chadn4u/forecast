-- Jalankan sekali setelah 001_create_forecast_schema.sql
-- psql -U <user> -d onlineorder -f migrations/002_add_enriched_columns.sql

ALTER TABLE forecast.daily_forecast
    ADD COLUMN IF NOT EXISTS avg_price_30d    NUMERIC,
    ADD COLUMN IF NOT EXISTS lost_revenue     NUMERIC,
    ADD COLUMN IF NOT EXISTS abc_class        VARCHAR(1),
    ADD COLUMN IF NOT EXISTS trend            VARCHAR(20),
    ADD COLUMN IF NOT EXISTS trend_pct        NUMERIC,
    ADD COLUMN IF NOT EXISTS days_of_supply   NUMERIC,
    ADD COLUMN IF NOT EXISTS reorder_urgency  VARCHAR(20),
    ADD COLUMN IF NOT EXISTS forecast_grade   VARCHAR(10);

CREATE INDEX IF NOT EXISTS idx_df_abc_class ON forecast.daily_forecast (run_date, abc_class);
CREATE INDEX IF NOT EXISTS idx_df_reorder   ON forecast.daily_forecast (run_date, reorder_urgency);
