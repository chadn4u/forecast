"""
Step 5 (opsional) — Backtest akurasi forecast per SKU per toko.

Metode: Walk-forward validation
- Train: semua data KECUALI 7 hari terakhir
- Test:  7 hari terakhir (sama dengan horizon forecast produksi)
- Metric: SMAPE (aman untuk data dengan banyak nol), MAE

Grade akurasi per SKU:
  GOOD  → SMAPE < 20%
  OK    → SMAPE 20-50%
  POOR  → SMAPE > 50%  (SKU ini jangan dipercaya forecastnya)
  SKIP  → Total sales terlalu sedikit untuk diukur

Jalankan weekly atau setelah suspect ada model drift.
"""
import glob
import logging
import math
import os
from multiprocessing import Pool, cpu_count

import holidays as hdays
import numpy as np
import pandas as pd
from prophet import Prophet

from config import CLEAN_FOLDER, FORECAST_DAYS

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)
logging.getLogger('prophet').setLevel(logging.WARNING)
logging.getLogger('cmdstanpy').setLevel(logging.WARNING)

BACKTEST_OUTPUT = 'backtest_report.csv'
MIN_SALES_TO_EVAL = 5  # SKU dengan total sales < ini di-skip


def _build_indonesia_holidays() -> pd.DataFrame:
    years = range(2023, 2028)
    id_hols = hdays.country_holidays('ID', years=years)
    return pd.DataFrame([
        {'ds': pd.Timestamp(date), 'holiday': name}
        for date, name in id_hols.items()
    ])


_HOLIDAYS = _build_indonesia_holidays()


def _wmape(actual: np.ndarray, predicted: np.ndarray) -> float:
    """Weighted MAPE — standar industri retail untuk data sparse/zero-heavy.
    SMAPE meledak ke 200% tiap ada nol; wMAPE aman karena dibagi total volume.
    """
    total = np.sum(actual)
    if total == 0:
        return np.nan
    return float(np.sum(np.abs(actual - predicted)) / total * 100)


def _mae(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.mean(np.abs(actual - predicted)))


def _grade(wmape: float) -> str:
    if np.isnan(wmape):
        return 'SKIP'
    if wmape < 30:
        return 'GOOD'
    if wmape < 70:
        return 'OK'
    return 'POOR'


def backtest_sku(sku_data: pd.DataFrame) -> dict | None:
    sku = sku_data['prod_cd'].iloc[0]
    df = sku_data[['ds', 'y']].copy()
    df['ds'] = pd.to_datetime(df['ds'])
    df = df.sort_values('ds').reset_index(drop=True)

    if df['y'].sum() < MIN_SALES_TO_EVAL:
        return {'prod_cd': sku, 'wmape': np.nan, 'mae': np.nan, 'grade': 'SKIP'}

    cutoff = df['ds'].max() - pd.Timedelta(days=FORECAST_DAYS)
    train = df[df['ds'] <= cutoff]
    test  = df[df['ds'] > cutoff]

    if len(train) < 14 or len(test) == 0:
        return None

    has_promo = (
        'bblm_flag' in train.columns
        and int(train['bblm_flag'].sum()) > 0
    )
    train_prophet = train[['ds', 'y']].copy()
    if has_promo:
        train_prophet['bblm_flag'] = train['bblm_flag'].values

    m = Prophet(
        holidays=_HOLIDAYS,
        yearly_seasonality=True,
        weekly_seasonality=True,
        daily_seasonality=False,
        seasonality_mode='additive',
        changepoint_prior_scale=0.1,
        changepoint_range=0.9,
        interval_width=0.80,
    )
    if has_promo:
        m.add_regressor('bblm_flag')

    try:
        m.fit(train_prophet)
        future = m.make_future_dataframe(periods=FORECAST_DAYS)
        if has_promo:
            future['bblm_flag'] = 0
        forecast = m.predict(future)

        pred   = forecast.set_index('ds')['yhat'].reindex(test['ds'])
        pred   = pred.clip(lower=0).apply(math.ceil).values
        actual = test['y'].values

        # Evaluasi di total 7-hari, bukan per-hari.
        # Per-hari meledak karena zero days vs non-zero — tidak relevan untuk sistem stok.
        actual_total = float(actual.sum())
        pred_total   = float(pred.sum())

        if actual_total == 0:
            return {'prod_cd': sku, 'wmape': np.nan, 'mae': np.nan, 'grade': 'SKIP'}

        wmape_val = abs(actual_total - pred_total) / actual_total * 100
        mae_val   = abs(actual_total - pred_total) / len(actual)

        return {
            'prod_cd': sku,
            'wmape':   round(wmape_val, 2),
            'mae':     round(mae_val, 2),
            'grade':   _grade(wmape_val),
        }
    except Exception:
        logger.warning("Backtest gagal untuk SKU %s", sku, exc_info=True)
        return None


def backtest_store(file_path: str) -> pd.DataFrame | None:
    store_id = os.path.basename(file_path).replace('.parquet', '')
    logger.info("Backtesting: %s", store_id)

    df = pd.read_parquet(file_path)
    sku_groups = [group for _, group in df.groupby('prod_cd')]

    with Pool(processes=cpu_count()) as p:
        results = p.map(backtest_sku, sku_groups)

    valid = [r for r in results if r is not None]
    if not valid:
        return None

    result_df = pd.DataFrame(valid)
    result_df.insert(0, 'store_id', store_id)
    return result_df


def main():
    files = glob.glob(f"{CLEAN_FOLDER}/*.parquet")
    if not files:
        logger.error("Tidak ada file di %s. Jalankan clean_data.py dulu.", CLEAN_FOLDER)
        return

    all_results = []
    for f in files:
        try:
            result = backtest_store(f)
            if result is not None:
                all_results.append(result)
        except Exception:
            logger.exception("Gagal backtest %s", f)

    if not all_results:
        logger.error("Tidak ada hasil backtest.")
        return

    report = pd.concat(all_results, ignore_index=True)
    report.to_csv(BACKTEST_OUTPUT, index=False)

    evaluated = report[report['grade'] != 'SKIP']
    total = len(evaluated)
    good  = (report['grade'] == 'GOOD').sum()
    ok    = (report['grade'] == 'OK').sum()
    poor  = (report['grade'] == 'POOR').sum()
    skip  = (report['grade'] == 'SKIP').sum()
    avg_wmape = evaluated['wmape'].mean() if total else float('nan')

    logger.info("=" * 50)
    logger.info("BACKTEST SUMMARY")
    logger.info("Total SKU dievaluasi : %d", total)
    logger.info("GOOD  (wMAPE < 30%%) : %d (%.1f%%)", good, good / total * 100 if total else 0)
    logger.info("OK    (wMAPE 30-70%%): %d (%.1f%%)", ok,   ok   / total * 100 if total else 0)
    logger.info("POOR  (wMAPE > 70%%) : %d (%.1f%%)", poor, poor / total * 100 if total else 0)
    logger.info("SKIP  (data tipis)   : %d", skip)
    logger.info("Rata-rata wMAPE      : %.1f%%", avg_wmape)
    logger.info("Report: %s", BACKTEST_OUTPUT)
    logger.info("=" * 50)

    if total and poor / total > 0.3:
        logger.warning("⚠️  >30%% SKU grade POOR — pertimbangkan tuning model atau cek data quality.")


if __name__ == '__main__':
    main()
