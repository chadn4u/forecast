import os
from dotenv import load_dotenv

load_dotenv()

DB_URL = os.getenv('DB_URL')
if not DB_URL:
    raise ValueError("DB_URL tidak ditemukan. Copy .env.example ke .env dan isi nilainya.")

# Folder pipeline
RAW_FOLDER = 'data_parquet'    # pakai folder existing, ganti ke 'data/raw' setelah re-fetch dari DB
CLEAN_FOLDER = 'data/clean'
FORECAST_FOLDER = 'data/forecast'
REPORT_OUTPUT = 'executive_summary_report.csv'

# Parameter forecast
FETCH_INTERVAL_MONTHS = 24
FORECAST_DAYS = 7
