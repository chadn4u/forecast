"""
Step 2 — Cleaning & preparation data sebelum forecast.

Yang dilakukan:
- Filter SKU dengan terlalu sedikit transaksi (tidak reliable untuk diforecast)
- Fill missing dates per SKU dengan qty=0 (Prophet butuh time series lengkap)
- Forward-fill harga (price) agar kolom tidak hilang
- Cap outlier ekstrem per SKU (3 sigma)
- Tambah fitur kalender: weekend, payday (berguna untuk regressors ke depan)
- Multiprocessing per toko untuk efisiensi
"""
import glob
import logging
import os
from multiprocessing import Pool, cpu_count

import pandas as pd

from config import CLEAN_FOLDER, RAW_FOLDER

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

MIN_TRX_DAYS = 5  # SKU dengan jumlah hari bertransaksi < ini di-skip


def _cap_outliers(series: pd.Series, sigma: float = 3.0) -> pd.Series:
    mean, std = series.mean(), series.std()
    if std == 0:
        return series
    return series.clip(lower=0, upper=mean + sigma * std)


def clean_store(file_path: str) -> str:
    store_id = os.path.basename(file_path).replace('.parquet', '')
    df = pd.read_parquet(file_path)
    df['ds'] = pd.to_datetime(df['ds'])

    # Filter SKU yang terlalu jarang transaksi — Prophet tidak bisa fit data tipis
    trx_days = df[df['y'] > 0].groupby('prod_cd')['ds'].nunique()
    active_skus = trx_days[trx_days >= MIN_TRX_DAYS].index
    df = df[df['prod_cd'].isin(active_skus)]

    if df.empty:
        logger.warning("Skip %s: tidak ada SKU dengan cukup transaksi.", store_id)
        return f"⚠️  Skip: {store_id}"

    n_filtered = len(trx_days) - len(active_skus)
    if n_filtered:
        logger.info("%s — skip %d SKU low-activity (< %d hari transaksi)", store_id, n_filtered, MIN_TRX_DAYS)

    # Buat grid lengkap: semua tanggal × semua SKU aktif
    date_range = pd.date_range(df['ds'].min(), df['ds'].max(), freq='D')
    all_skus   = df['prod_cd'].unique()
    full_idx   = pd.MultiIndex.from_product([date_range, all_skus], names=['ds', 'prod_cd'])

    df_full = (
        df.set_index(['ds', 'prod_cd'])
        .reindex(full_idx)
        .reset_index()
    )
    df_full['y'] = df_full['y'].fillna(0)

    # Forward-fill harga per SKU, bfill untuk gap di awal
    df_full = df_full.sort_values(['prod_cd', 'ds'])
    df_full['price'] = df_full.groupby('prod_cd')['price'].ffill()
    df_full['price'] = df_full.groupby('prod_cd')['price'].bfill()

    # bblm_flag: hari tanpa transaksi = 0 (tidak ada promo)
    if 'bblm_flag' in df_full.columns:
        df_full['bblm_flag'] = df_full['bblm_flag'].fillna(0).astype(int)

    # Cap outlier per SKU
    df_full['y'] = df_full.groupby('prod_cd')['y'].transform(_cap_outliers)

    # Fitur kalender (tersedia untuk regressors Prophet jika dipakai ke depan)
    df_full['is_weekend'] = df_full['ds'].dt.dayofweek.isin([5, 6]).astype(int)
    df_full['is_payday']  = (df_full['ds'].dt.day >= 25).astype(int)

    out_path = os.path.join(CLEAN_FOLDER, f'{store_id}.parquet')
    df_full.to_parquet(out_path, index=False)
    logger.info("Cleaned %s: %d rows, %d SKUs aktif", store_id, len(df_full), len(all_skus))
    return f"✅ {store_id}: {len(df_full)} rows, {len(all_skus)} SKUs"


def _clean_store_safe(file_path: str) -> str:
    try:
        return clean_store(file_path)
    except Exception as e:
        logger.exception("Gagal clean %s", file_path)
        return f"❌ Error: {os.path.basename(file_path)} — {e}"


def main():
    os.makedirs(CLEAN_FOLDER, exist_ok=True)
    files = glob.glob(f"{RAW_FOLDER}/*.parquet")

    if not files:
        logger.error("Tidak ada file parquet di %s. Jalankan forecast.py dulu.", RAW_FOLDER)
        return

    workers = min(cpu_count(), len(files))
    logger.info("Cleaning %d toko dengan %d workers...", len(files), workers)

    with Pool(processes=workers) as pool:
        results = pool.map(_clean_store_safe, files)

    for r in results:
        print(r)

    success = sum(1 for r in results if r.startswith('✅'))
    logger.info("Cleaning selesai: %d/%d toko berhasil", success, len(files))


if __name__ == '__main__':
    main()
