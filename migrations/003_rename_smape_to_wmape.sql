-- Rename metric column: SMAPE diganti wMAPE (lebih akurat untuk data retail sparse)
-- psql -U <user> -d onlineorder -f migrations/003_rename_smape_to_wmape.sql

ALTER TABLE forecast.backtest_results RENAME COLUMN smape TO wmape;
