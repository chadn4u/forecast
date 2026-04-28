"""
Step 3 — Jalankan Prophet forecast per SKU per toko.

Best practices yang diterapkan:
- yearly_seasonality=True (data 13 bulan, pola tahunan wajib ditangkap)
- changepoint_range=0.9 — default 0.8 buta terhadap 20% data terbaru, krusial untuk retail
- changepoint_prior_scale=0.1 — sedikit lebih fleksibel untuk volatilitas retail
- Tambah hari libur nasional Indonesia via package `holidays`
- Simpan yhat_lower / yhat_upper (confidence interval 80%) untuk dashboard
- Hapus filter top-50 SKU (semua SKU aktif diforecast)
- Multiprocessing per SKU, sequential per toko (hindari nested Pool)
- math.ceil untuk pembulatan qty (selalu ke atas, aman untuk stok)
"""
import glob
import logging
import math
import os
from multiprocessing import Pool, cpu_count

import holidays as hdays
import pandas as pd
from prophet import Prophet

from config import CLEAN_FOLDER, FORECAST_DAYS, FORECAST_FOLDER

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

logging.getLogger('prophet').setLevel(logging.WARNING)
logging.getLogger('cmdstanpy').setLevel(logging.WARNING)


def _build_indonesia_holidays() -> pd.DataFrame:
    years = range(2023, 2028)
    id_hols = hdays.country_holidays('ID', years=years)
    return pd.DataFrame([
        {'ds': pd.Timestamp(date), 'holiday': name}
        for date, name in id_hols.items()
    ])


_HOLIDAYS = _build_indonesia_holidays()


def run_forecast_per_sku(sku_data: pd.DataFrame):
    sku = sku_data['prod_cd'].iloc[0]
    df_prophet = sku_data[['ds', 'y']].copy()
    df_prophet['ds'] = pd.to_datetime(df_prophet['ds'])

    if df_prophet['y'].sum() == 0 or len(df_prophet) < 14:
        return None

    # Aktifkan bblm_flag sebagai regressor hanya untuk SKU yang punya promo history
    has_promo = (
        'bblm_flag' in sku_data.columns
        and int(sku_data['bblm_flag'].sum()) > 0
    )
    if has_promo:
        df_prophet['bblm_flag'] = sku_data['bblm_flag'].values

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
        m.fit(df_prophet)
        future = m.make_future_dataframe(periods=FORECAST_DAYS)
        if has_promo:
            future['bblm_flag'] = 0  # asumsi tidak ada promo di periode forecast
        forecast = m.predict(future)

        res = forecast[['ds', 'yhat', 'yhat_lower', 'yhat_upper']].tail(FORECAST_DAYS).copy()
        res['yhat']       = res['yhat'].clip(lower=0).apply(math.ceil)
        res['yhat_lower'] = res['yhat_lower'].clip(lower=0).round(1)
        res['yhat_upper'] = res['yhat_upper'].clip(lower=0).round(1)
        res['prod_cd']    = sku
        return res

    except Exception:
        logger.warning("Prophet gagal untuk SKU %s", sku, exc_info=True)
        return None


def process_store(file_path: str):
    store_id = os.path.basename(file_path).replace('.parquet', '')
    logger.info("Forecasting: %s", store_id)

    df = pd.read_parquet(file_path)
    sku_groups = [group for _, group in df.groupby('prod_cd')]
    logger.info("%s — total SKU: %d", store_id, len(sku_groups))

    with Pool(processes=cpu_count()) as p:
        results = p.map(run_forecast_per_sku, sku_groups)

    valid = [r for r in results if r is not None]
    if not valid:
        logger.warning("Tidak ada forecast valid untuk %s", store_id)
        return

    final = pd.concat(valid, ignore_index=True)
    out_path = os.path.join(FORECAST_FOLDER, f'{store_id}_next_{FORECAST_DAYS}days.csv')
    final.to_csv(out_path, index=False)
    logger.info("✅ %s selesai — %d SKUs berhasil diforecast", store_id, len(valid))


def main():
    os.makedirs(FORECAST_FOLDER, exist_ok=True)
    files = glob.glob(f"{CLEAN_FOLDER}/*.parquet")

    if not files:
        logger.error("Tidak ada file clean parquet di %s. Jalankan clean_data.py dulu.", CLEAN_FOLDER)
        return

    for f in files:
        try:
            process_store(f)
        except Exception:
            logger.exception("Gagal forecast %s", f)

    logger.info("Semua forecast selesai: %d toko diproses", len(files))


if __name__ == '__main__':
    main()
