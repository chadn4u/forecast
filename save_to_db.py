"""
Step 5 — Simpan hasil forecast ke PostgreSQL supaya bisa di-query Next.js dashboard.

Yang disimpan:
- forecast.daily_forecast   : hasil forecast per SKU per hari (long format)
- forecast.backtest_results : akurasi model (jika backtest_report.csv ada)
- forecast.pipeline_runs    : health check / audit log pipeline

Enrichment (senior DA quality):
- avg_price_30d     : rata-rata harga jual 30 hari terakhir dari transaksi aktual
- potential_revenue : total_7d × avg_price_30d (fallback ke sale_prc jika tidak ada transaksi)
- lost_revenue      : estimasi revenue hilang untuk SKU OOS (forecast × avg_price_30d)
- abc_class         : A (top 70% revenue hist), B (70-90%), C (sisanya)
- trend             : GROWING / STABLE / DECLINING / NEW / DEAD
- trend_pct         : pct perubahan qty 30d vs 30d sebelumnya
- days_of_supply    : stk_qty / (total_7d / 7) — berapa hari stok cukup
- reorder_urgency   : IMMEDIATE (≤3d), THIS_WEEK (≤7d), NEXT_WEEK (≤14d), OK
- forecast_grade    : dari backtest_report.csv (GOOD/OK/POOR/SKIP)
"""
import glob
import logging
import math
import os
import re
import time
from datetime import date

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, text

from config import DB_URL, FORECAST_FOLDER

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

BACKTEST_OUTPUT = 'backtest_report.csv'
_STORE_CD_PATTERN = re.compile(r'^store_(.+?)_next_\d+days\.csv$')

# ── Master: stok & harga current (synced dari core, always current) ─────────
_MASTER_QUERY = """
    SELECT
        p.prod_cd,
        p.prod_nm,
        c.l1_nm AS kategori,
        s.str_cd,
        s.stk_qty,
        s.sale_prc
    FROM prod_order.mst_product_info p
    JOIN prod_order.mst_product_stock_pricing s ON p.prod_cd = s.prod_cd
    JOIN prod_order.mst_category c ON p.l4_cd = c.l4_cd
"""

# ── Historical: semua transaksi dari 2023 untuk enrichment ──────────────────
_HISTORICAL_QUERY = """
    SELECT
        c.str_cd,
        c.prod_cd,
        c.created_date::date                                    AS trx_date,
        SUM(c.qty)                                              AS qty,
        AVG(c.sale_prc)                                         AS sale_prc
    FROM prod_order.trx_ord_child c
    JOIN prod_order.trx_ord_parent p
        ON c.trx_id = p.trx_id AND c.invoice_no = p.invoice_no
    WHERE c.created_date >= '2023-01-01'
      AND c.created_date <  CURRENT_DATE
      AND p.ord_stat_id IN ('1', '2', '3', '4')
    GROUP BY c.str_cd, c.prod_cd, c.created_date::date
"""


# ── Loaders ──────────────────────────────────────────────────────────────────

def _load_forecast_long() -> pd.DataFrame:
    files = glob.glob(f"{FORECAST_FOLDER}/*.csv")
    frames = []
    for f in files:
        m = _STORE_CD_PATTERN.match(os.path.basename(f))
        if not m:
            continue
        df = pd.read_csv(f, dtype={'prod_cd': str})
        df['str_cd'] = m.group(1)
        frames.append(df)
    if not frames:
        raise FileNotFoundError(f"Tidak ada CSV di {FORECAST_FOLDER}")
    return pd.concat(frames, ignore_index=True)


def _load_backtest_grades() -> pd.DataFrame:
    if not os.path.exists(BACKTEST_OUTPUT):
        return pd.DataFrame(columns=['store_id', 'prod_cd', 'grade'])
    df = pd.read_csv(BACKTEST_OUTPUT)
    df = df.rename(columns={'store_id': 'str_cd'})
    df['str_cd']  = df['str_cd'].astype(str).str.strip()
    df['prod_cd'] = df['prod_cd'].astype(str).str.strip()
    return df[['str_cd', 'prod_cd', 'grade']].drop_duplicates(subset=['str_cd', 'prod_cd'])


# ── Enrichment helpers ────────────────────────────────────────────────────────

def _compute_price_and_trend(hist: pd.DataFrame) -> pd.DataFrame:
    """
    Dari historical daily, hitung per (str_cd, prod_cd):
      - avg_price_30d  : avg harga 30 hari terakhir
      - qty_30d        : total qty 30 hari terakhir
      - qty_prev_30d   : total qty 30 hari sebelumnya (30-60 hari lalu)
      - total_revenue_hist : total revenue semua periode (untuk ABC)
    """
    today = pd.Timestamp('today').normalize()
    cutoff_30  = today - pd.Timedelta(days=30)
    cutoff_60  = today - pd.Timedelta(days=60)

    hist['trx_date'] = pd.to_datetime(hist['trx_date'])

    # Revenue per transaksi row
    hist['revenue'] = hist['qty'] * hist['sale_prc']

    # Total revenue historis (seluruh periode) per (str_cd, prod_cd)
    rev_total = (
        hist.groupby(['str_cd', 'prod_cd'])['revenue']
        .sum().reset_index()
        .rename(columns={'revenue': 'total_revenue_hist'})
    )

    # Periode 30 hari terakhir — weighted avg harga tanpa groupby.apply (pandas 2.x safe)
    h30 = hist[hist['trx_date'] >= cutoff_30].copy()
    h30['_w_revenue'] = h30['sale_prc'] * h30['qty'].clip(lower=0.001)
    h30['_w_qty']     = h30['qty'].clip(lower=0.001)
    price_agg = h30.groupby(['str_cd', 'prod_cd']).agg(
        _w_revenue=('_w_revenue', 'sum'),
        _w_qty=('_w_qty', 'sum'),
    ).reset_index()
    price_agg['avg_price_30d'] = price_agg['_w_revenue'] / price_agg['_w_qty']
    price_30 = price_agg[['str_cd', 'prod_cd', 'avg_price_30d']]
    qty_30 = (
        h30.groupby(['str_cd', 'prod_cd'])['qty']
        .sum().reset_index()
        .rename(columns={'qty': 'qty_30d'})
    )

    # Periode 30-60 hari lalu
    h_prev = hist[(hist['trx_date'] >= cutoff_60) & (hist['trx_date'] < cutoff_30)]
    qty_prev = (
        h_prev.groupby(['str_cd', 'prod_cd'])['qty']
        .sum().reset_index()
        .rename(columns={'qty': 'qty_prev_30d'})
    )

    result = rev_total \
        .merge(price_30, on=['str_cd', 'prod_cd'], how='left') \
        .merge(qty_30,   on=['str_cd', 'prod_cd'], how='left') \
        .merge(qty_prev, on=['str_cd', 'prod_cd'], how='left')

    result['qty_30d']      = result['qty_30d'].fillna(0)
    result['qty_prev_30d'] = result['qty_prev_30d'].fillna(0)
    return result


def _compute_abc(df: pd.DataFrame) -> pd.DataFrame:
    """ABC classification berdasarkan total_revenue_hist per store.
    Dihitung dengan explicit loop — hindari groupby.apply yang drop kolom di pandas 2.x.
    """
    result = df.copy()
    result['abc_class'] = 'C'

    for str_cd, grp in result.groupby('str_cd'):
        total = grp['total_revenue_hist'].sum()
        if total == 0:
            continue
        idx_sorted = grp.sort_values('total_revenue_hist', ascending=False).index
        cum_pct = result.loc[idx_sorted, 'total_revenue_hist'].cumsum() / total
        result.loc[idx_sorted[cum_pct <= 0.70], 'abc_class'] = 'A'
        result.loc[idx_sorted[(cum_pct > 0.70) & (cum_pct <= 0.90)], 'abc_class'] = 'B'

    return result


def _compute_trend(qty_30d: float, qty_prev_30d: float) -> tuple:
    """Return (trend_label, trend_pct)."""
    if qty_prev_30d == 0 and qty_30d == 0:
        return 'DEAD', 0.0
    if qty_prev_30d == 0:
        return 'NEW', 100.0
    pct = (qty_30d - qty_prev_30d) / qty_prev_30d * 100
    if pct > 10:
        return 'GROWING', round(pct, 1)
    if pct < -10:
        return 'DECLINING', round(pct, 1)
    return 'STABLE', round(pct, 1)


def _compute_dos(stk_qty: float, total_7d: float) -> float:
    """Days of Supply. Returns inf jika total_7d == 0."""
    daily_avg = total_7d / 7
    if daily_avg <= 0:
        return float('inf')
    return round(stk_qty / daily_avg, 1)


def _reorder_urgency(dos: float) -> str:
    if dos <= 3:
        return 'IMMEDIATE'
    if dos <= 7:
        return 'THIS_WEEK'
    if dos <= 14:
        return 'NEXT_WEEK'
    return 'OK'


# ── Main builder ─────────────────────────────────────────────────────────────

def _build_forecast_rows(
    df_forecast: pd.DataFrame,
    master_df: pd.DataFrame,
    hist_df: pd.DataFrame,
    grades_df: pd.DataFrame,
    run_date: date,
) -> pd.DataFrame:

    df = df_forecast.copy()
    df['ds']   = pd.to_datetime(df['ds'])
    df['yhat'] = df['yhat'].clip(lower=0).apply(math.ceil)

    # ── Normalise keys ───────────────────────────────────────────────────────
    for frame in (df, master_df, hist_df, grades_df):
        if 'prod_cd' in frame.columns:
            frame['prod_cd'] = frame['prod_cd'].astype(str).str.strip()
        if 'str_cd' in frame.columns:
            frame['str_cd'] = frame['str_cd'].astype(str).str.strip()

    # ── total_7d per (str_cd, prod_cd) ──────────────────────────────────────
    total_7d = (
        df.groupby(['str_cd', 'prod_cd'])['yhat']
        .sum().reset_index()
        .rename(columns={'yhat': 'total_7d'})
    )
    df = df.merge(total_7d, on=['str_cd', 'prod_cd'], how='left')

    # ── Merge master (deduplicated) ──────────────────────────────────────────
    master_df = master_df.drop_duplicates(subset=['str_cd', 'prod_cd'], keep='first')
    df = df.merge(master_df, on=['str_cd', 'prod_cd'], how='left')
    df = df.dropna(subset=['prod_nm'])

    # ── Compute historical enrichment ────────────────────────────────────────
    enriched = _compute_price_and_trend(hist_df)
    enriched = _compute_abc(enriched)

    trend_labels = enriched.apply(
        lambda r: _compute_trend(r['qty_30d'], r['qty_prev_30d']), axis=1
    )
    enriched['trend']     = trend_labels.apply(lambda x: x[0])
    enriched['trend_pct'] = trend_labels.apply(lambda x: x[1])

    df = df.merge(
        enriched[['str_cd', 'prod_cd', 'avg_price_30d', 'total_revenue_hist',
                  'abc_class', 'trend', 'trend_pct']],
        on=['str_cd', 'prod_cd'], how='left'
    )

    # avg_price_30d fallback ke sale_prc dari master jika tidak ada transaksi 30 hari
    df['avg_price_30d'] = df['avg_price_30d'].fillna(df['sale_prc'])

    # ── Revenue & status ────────────────────────────────────────────────────
    df['potential_revenue'] = df['total_7d'] * df['avg_price_30d']

    # Priority: OOS > KRITIS > SLOW > AMAN
    df['stock_status'] = 'AMAN'
    df.loc[df['total_7d'] == 0,                                     'stock_status'] = '💤 SLOW'
    df.loc[(df['total_7d'] > df['stk_qty']) & (df['stk_qty'] > 0), 'stock_status'] = '⚠️ KRITIS'
    df.loc[df['stk_qty'] <= 0,                                      'stock_status'] = '❌ OOS'

    # Lost revenue: estimasi revenue hilang hanya untuk OOS
    df['lost_revenue'] = np.where(
        df['stock_status'] == '❌ OOS',
        df['total_7d'] * df['avg_price_30d'],
        0.0,
    )

    # ── Days of Supply & Reorder Urgency ────────────────────────────────────
    df['days_of_supply'] = df.apply(
        lambda r: _compute_dos(r['stk_qty'], r['total_7d']), axis=1
    )
    df['days_of_supply'] = df['days_of_supply'].replace(float('inf'), None)

    df['reorder_urgency'] = df.apply(
        lambda r: _reorder_urgency(
            r['days_of_supply'] if r['days_of_supply'] is not None else 999
        ),
        axis=1,
    )

    # ── Forecast grade dari backtest ─────────────────────────────────────────
    if not grades_df.empty:
        df = df.merge(grades_df.rename(columns={'grade': 'forecast_grade'}),
                      on=['str_cd', 'prod_cd'], how='left')
    else:
        df['forecast_grade'] = None

    # ── ABC fallback untuk SKU tanpa histori ────────────────────────────────
    df['abc_class'] = df['abc_class'].fillna('C')
    df['trend']     = df['trend'].fillna('NEW')
    df['trend_pct'] = df['trend_pct'].fillna(0.0)

    # ── Metadata ─────────────────────────────────────────────────────────────
    df['run_date']      = run_date
    df['forecast_date'] = df['ds'].dt.date

    df = df.drop_duplicates(subset=['str_cd', 'prod_cd', 'forecast_date'])

    return df[[
        'run_date', 'str_cd', 'prod_cd', 'prod_nm', 'kategori',
        'stk_qty', 'sale_prc', 'avg_price_30d', 'stock_status',
        'forecast_date', 'yhat', 'total_7d', 'potential_revenue',
        'lost_revenue', 'abc_class', 'trend', 'trend_pct',
        'days_of_supply', 'reorder_urgency', 'forecast_grade',
    ]]


# ── DB writers ────────────────────────────────────────────────────────────────

def _upsert_forecast(engine, rows: pd.DataFrame, run_date: date):
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM forecast.daily_forecast WHERE run_date = :d"),
            {'d': run_date},
        )
        rows.to_sql(
            'daily_forecast', conn,
            schema='forecast', if_exists='append', index=False,
            method='multi', chunksize=500,
        )
    logger.info("Upsert daily_forecast: %d rows untuk %s", len(rows), run_date)


def _upsert_backtest(engine, run_date: date):
    if not os.path.exists(BACKTEST_OUTPUT):
        return
    df = pd.read_csv(BACKTEST_OUTPUT)
    df['run_date'] = run_date
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM forecast.backtest_results WHERE run_date = :d"),
            {'d': run_date},
        )
        df.to_sql(
            'backtest_results', conn,
            schema='forecast', if_exists='append', index=False,
            method='multi', chunksize=500,
        )
    logger.info("Upsert backtest_results: %d rows", len(df))


def log_pipeline_run(engine, run_date: date, run_type: str, status: str,
                     total_stores: int, total_skus: int, duration: float, notes: str = ''):
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO forecast.pipeline_runs
                (run_date, run_type, status, total_stores, total_skus, duration_seconds, notes)
            VALUES
                (:run_date, :run_type, :status, :total_stores, :total_skus, :duration, :notes)
        """), {
            'run_date': run_date, 'run_type': run_type, 'status': status,
            'total_stores': total_stores, 'total_skus': total_skus,
            'duration': round(duration, 1), 'notes': notes,
        })


# ── Entrypoint ────────────────────────────────────────────────────────────────

def main():
    t0 = time.time()
    run_date = date.today()
    engine = create_engine(DB_URL)

    try:
        logger.info("Memuat hasil forecast CSV...")
        df_forecast = _load_forecast_long()

        logger.info("Mengambil master data dari DB...")
        with engine.connect() as conn:
            master_df = pd.read_sql(_MASTER_QUERY, conn)

        logger.info("Mengambil historical transaksi dari 2023 (ini bisa 1-2 menit)...")
        with engine.connect() as conn:
            hist_df = pd.read_sql(_HISTORICAL_QUERY, conn)
        logger.info("Historical loaded: %d rows", len(hist_df))

        grades_df = _load_backtest_grades()

        rows = _build_forecast_rows(df_forecast, master_df, hist_df, grades_df, run_date)

        _upsert_forecast(engine, rows, run_date)
        _upsert_backtest(engine, run_date)

        total_stores = rows['str_cd'].nunique()
        total_skus   = rows['prod_cd'].nunique()
        duration     = time.time() - t0

        log_pipeline_run(engine, run_date, 'daily', 'success',
                         total_stores, total_skus, duration)
        logger.info(
            "✅ Save to DB selesai — %d toko, %d SKUs (%.1fs)",
            total_stores, total_skus, duration,
        )

    except Exception:
        duration = time.time() - t0
        logger.exception("Save to DB gagal")
        try:
            log_pipeline_run(engine, run_date, 'daily', 'failed',
                             0, 0, duration, notes='see server logs')
        except Exception:
            pass
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
