"""
Pipeline orchestrator.

Penggunaan:
    python main.py             # daily  — fetch + clean + forecast + report
    python main.py --backtest  # weekly — tambah backtest akurasi model

Steps daily:
    1. forecast.py         — Fetch data dari PostgreSQL → data/raw/
    2. clean_data.py       — Fill missing dates, cap outliers → data/clean/
    3. forecast_engine.py  — Prophet forecast per SKU → data/forecast/
    4. executive_report.py — Generate executive summary CSV

Step tambahan --backtest:
    5. backtest.py         — Walk-forward validation → backtest_report.csv
"""
import logging
import sys
import time

import backtest
import clean_data
import executive_report
import forecast
import forecast_engine
import save_to_db

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

_DAILY_STEPS = [
    ("Fetch Data dari PostgreSQL",  forecast.main),
    ("Clean & Prepare Data",        clean_data.main),
    ("Prophet Forecast per SKU",    forecast_engine.main),
    ("Generate Executive Report",   executive_report.main),
    ("Save to PostgreSQL",          save_to_db.main),
]

_WEEKLY_STEPS = [
    ("Fetch Data dari PostgreSQL",  forecast.main),
    ("Clean & Prepare Data",        clean_data.main),
    ("Prophet Forecast per SKU",    forecast_engine.main),
    ("Generate Executive Report",   executive_report.main),
    ("Backtest Akurasi Model",      backtest.main),
    ("Save to PostgreSQL",          save_to_db.main),
]


def run_pipeline(with_backtest: bool = False):
    steps = _WEEKLY_STEPS if with_backtest else _DAILY_STEPS
    pipeline_start = time.time()

    for i, (name, fn) in enumerate(steps, start=1):
        logger.info("=" * 55)
        logger.info("STEP %d/%d — %s", i, len(steps), name)
        logger.info("=" * 55)
        step_start = time.time()
        fn()
        logger.info("Step %d selesai dalam %.1fs", i, time.time() - step_start)

    logger.info("=" * 55)
    logger.info("Pipeline selesai dalam %.1fs", time.time() - pipeline_start)
    logger.info("Output: executive_summary_report.csv")
    if with_backtest:
        logger.info("Backtest : backtest_report.csv")
    logger.info("=" * 55)


if __name__ == '__main__':
    run_pipeline(with_backtest='--backtest' in sys.argv)
