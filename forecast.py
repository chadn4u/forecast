"""
Step 1 — Fetch data transaksi dari PostgreSQL per toko, simpan ke parquet.
"""
import logging
import os
from multiprocessing import Pool, cpu_count

import pandas as pd
from sqlalchemy import create_engine, text

from config import DB_URL, FETCH_INTERVAL_MONTHS, RAW_FOLDER

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

_QUERY = text("""
    SELECT
        c.created_date::date      AS ds,
        c.prod_cd,
        SUM(c.qty)                AS y,
        AVG(c.sale_prc)           AS price,
        MAX(c.bblm_flag)          AS bblm_flag
    FROM prod_order.trx_ord_child c
    JOIN prod_order.trx_ord_parent p
        ON c.trx_id = p.trx_id AND c.invoice_no = p.invoice_no
    WHERE c.str_cd = :str_cd
      AND c.created_date >= CURRENT_DATE - make_interval(months => :months)
      AND c.created_date <  CURRENT_DATE
      AND p.ord_stat_id IN ('1', '2', '3', '4')
    GROUP BY 1, 2
""")


def fetch_store_data(str_cd: str) -> str:
    engine = create_engine(DB_URL)
    try:
        with engine.connect() as conn:
            df = pd.read_sql(_QUERY, conn, params={'str_cd': str_cd, 'months': FETCH_INTERVAL_MONTHS})

        if df.empty:
            logger.warning("Empty data — store %s", str_cd)
            return f"⚠️  Empty: {str_cd}"

        # Jaga leading zero prod_cd (misal '01234') — pandas auto-infer bisa strip ke int
        df['prod_cd'] = df['prod_cd'].astype(str).str.strip()

        out = os.path.join(RAW_FOLDER, f'store_{str_cd}.parquet')
        df.to_parquet(out, index=False)
        logger.info("Saved %d rows — store %s", len(df), str_cd)
        return f"✅ {str_cd}: {len(df)} rows"

    except Exception:
        logger.exception("Failed to fetch store %s", str_cd)
        return f"❌ Error: {str_cd}"
    finally:
        engine.dispose()


def main():
    os.makedirs(RAW_FOLDER, exist_ok=True)

    engine = create_engine(DB_URL)
    try:
        stores_df = pd.read_sql(
            "SELECT str_cd FROM prod_order.mst_store WHERE active = 1", engine
        )
    except Exception:
        logger.exception("Gagal koneksi ke database")
        return
    finally:
        engine.dispose()

    store_list = stores_df['str_cd'].tolist()
    logger.info("Total toko: %d | CPU cores: %d", len(store_list), cpu_count())

    with Pool(processes=cpu_count()) as pool:
        results = pool.map(fetch_store_data, store_list)

    for res in results:
        print(res)

    success = sum(1 for r in results if r.startswith('✅'))
    logger.info("Selesai: %d/%d toko berhasil di-fetch", success, len(store_list))


if __name__ == '__main__':
    main()
