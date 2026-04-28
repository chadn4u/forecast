"""
Step 4 — Generate executive summary report (CSV).

Gabungkan hasil forecast + master produk/stok dari DB,
lalu output CSV dengan status stok dan potential revenue.

Catatan: report ini pakai sale_prc dari master (snapshot current).
Untuk analitik harga historis yang lebih akurat, gunakan data di forecast.daily_forecast (DB).
"""
import glob
import logging
import math
import os
import re
from datetime import datetime

import pandas as pd
from sqlalchemy import create_engine

from config import DB_URL, FORECAST_DAYS, FORECAST_FOLDER, REPORT_OUTPUT

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

_MASTER_QUERY = """
    SELECT
        p.prod_cd,
        p.prod_nm,
        c.l1_nm   AS kategori,
        s.str_cd,
        s.stk_qty,
        s.sale_prc
    FROM prod_order.mst_product_info p
    JOIN prod_order.mst_product_stock_pricing s ON p.prod_cd = s.prod_cd
    JOIN prod_order.mst_category c ON p.l4_cd = c.l4_cd
"""

_STORE_CD_PATTERN = re.compile(r'^store_(.+?)_next_\d+days\.csv$')


def _parse_store_cd(filename: str):
    m = _STORE_CD_PATTERN.match(filename)
    return m.group(1) if m else None


def _load_forecasts() -> pd.DataFrame:
    files = glob.glob(f"{FORECAST_FOLDER}/*.csv")
    if not files:
        raise FileNotFoundError(f"Tidak ada file CSV di {FORECAST_FOLDER}. Jalankan forecast_engine.py dulu.")

    frames = []
    for f in files:
        store_cd = _parse_store_cd(os.path.basename(f))
        if store_cd is None:
            logger.warning("Nama file tidak dikenali, skip: %s", f)
            continue
        try:
            df = pd.read_csv(f, dtype={'prod_cd': str})
            df['str_cd'] = store_cd
            frames.append(df)
        except Exception:
            logger.exception("Gagal baca %s", f)

    return pd.concat(frames, ignore_index=True)


def main():
    today_str = datetime.now().strftime('%Y-%m-%d')

    logger.info("Mengambil data master dari database...")
    engine = create_engine(DB_URL)
    try:
        master_df = pd.read_sql(_MASTER_QUERY, engine)
    except Exception:
        logger.exception("Gagal ambil master data")
        return
    finally:
        engine.dispose()

    logger.info("Memuat hasil forecast...")
    try:
        df_forecast = _load_forecasts()
    except FileNotFoundError as e:
        logger.error(str(e))
        return

    df_forecast['ds']   = pd.to_datetime(df_forecast['ds'])
    df_forecast         = df_forecast[df_forecast['ds'] >= pd.to_datetime(today_str)]
    df_forecast['yhat'] = df_forecast['yhat'].clip(lower=0).apply(math.ceil)
    df_forecast['ds']   = df_forecast['ds'].dt.strftime('%Y-%m-%d')

    # Pivot: tanggal jadi kolom
    logger.info("Membuat pivot harian...")
    daily_pivot = df_forecast.pivot_table(
        index=['str_cd', 'prod_cd'],
        columns='ds',
        values='yhat',
        aggfunc='sum',
    ).reset_index().fillna(0)

    date_cols = sorted(c for c in daily_pivot.columns if c not in ['str_cd', 'prod_cd'])
    daily_pivot['total_7d'] = daily_pivot[date_cols].sum(axis=1)

    # Confidence interval: rata-rata yhat_lower / yhat_upper per (str_cd, prod_cd)
    if 'yhat_lower' in df_forecast.columns:
        ci = df_forecast.groupby(['str_cd', 'prod_cd']).agg(
            yhat_lower_avg=('yhat_lower', 'mean'),
            yhat_upper_avg=('yhat_upper', 'mean'),
        ).reset_index()
        daily_pivot = daily_pivot.merge(ci, on=['str_cd', 'prod_cd'], how='left')

    for df in (daily_pivot, master_df):
        df['prod_cd'] = df['prod_cd'].astype(str).str.strip()
        df['str_cd']  = df['str_cd'].astype(str).str.strip()

    # Deduplicate master sebelum merge
    master_df = master_df.drop_duplicates(subset=['str_cd', 'prod_cd'], keep='first')

    logger.info("Menggabungkan data...")
    final = pd.merge(daily_pivot, master_df, on=['str_cd', 'prod_cd'], how='left')
    final = final.dropna(subset=['prod_nm'])

    final['potential_revenue'] = final['total_7d'] * final['sale_prc']

    # Priority: OOS > KRITIS > SLOW > AMAN
    final['stock_status'] = 'AMAN'
    final.loc[final['total_7d'] == 0,                                          'stock_status'] = '💤 SLOW'
    final.loc[(final['total_7d'] > final['stk_qty']) & (final['stk_qty'] > 0), 'stock_status'] = '⚠️ KRITIS'
    final.loc[final['stk_qty'] <= 0,                                           'stock_status'] = '❌ OOS'

    ci_cols = [c for c in ['yhat_lower_avg', 'yhat_upper_avg'] if c in final.columns]
    final_cols = (
        ['str_cd', 'prod_cd', 'prod_nm', 'kategori', 'stk_qty', 'sale_prc', 'stock_status']
        + date_cols
        + ['total_7d', 'potential_revenue']
        + ci_cols
    )
    final[final_cols].to_csv(REPORT_OUTPUT, index=False)

    critical = final['stock_status'].isin(['⚠️ KRITIS', '❌ OOS']).sum()
    logger.info("Report selesai: %s", REPORT_OUTPUT)
    logger.info("Total potensi sales %d hari: Rp %s", FORECAST_DAYS, f"{final['potential_revenue'].sum():,.0f}")
    logger.info("Produk Kritis/OOS: %d SKU", critical)


if __name__ == '__main__':
    main()
