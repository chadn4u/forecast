#!/bin/bash
# Setup script untuk Oracle Linux 8/9
# Jalankan sebagai user yang akan run cron (bukan root)
# Usage: bash deploy/setup.sh [install_dir]
#   Default install_dir: /opt/forecast

set -e

INSTALL_DIR=${1:-/opt/forecast}
PYTHON=python3.11

echo "=== Forecast Pipeline Setup ==="
echo "Install dir : $INSTALL_DIR"

# 1. Install system dependencies
echo "[1/5] Install system packages..."
sudo dnf install -y python3.11 python3.11-pip python3.11-devel gcc gcc-c++ make

# 2. Pindah file ke install dir kalau belum di sana
if [ "$(realpath .)" != "$(realpath $INSTALL_DIR)" ]; then
    sudo mkdir -p "$INSTALL_DIR"
    sudo cp -r . "$INSTALL_DIR/"
    sudo chown -R "$(whoami)": "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

# 3. Virtual environment
echo "[2/5] Membuat virtual environment..."
$PYTHON -m venv venv
source venv/bin/activate

# 4. Install Python packages (prophet bisa makan ~5 menit pertama kali)
echo "[3/5] Install Python packages..."
pip install --upgrade pip
pip install -r requirements.txt

# 5. Setup folder + .env
echo "[4/5] Setup folder dan config..."
mkdir -p data/raw data/clean data/forecast logs

if [ ! -f .env ]; then
    cp .env.example .env
    echo ""
    echo "⚠️  PENTING: Edit .env sebelum lanjut!"
    echo "    nano $INSTALL_DIR/.env"
    echo ""
fi

# 6. Register cron jobs (replace kalau sudah ada)
echo "[5/5] Setup cron jobs..."
CRON_DAILY="0 2 * * * cd $INSTALL_DIR && venv/bin/python main.py >> logs/daily.log 2>&1"
CRON_WEEKLY="0 3 * * 1 cd $INSTALL_DIR && venv/bin/python main.py --backtest >> logs/weekly.log 2>&1"

(crontab -l 2>/dev/null | grep -v "forecast/main.py"; echo "$CRON_DAILY"; echo "$CRON_WEEKLY") | crontab -

echo ""
echo "=== Setup Selesai ==="
echo ""
echo "Cron terdaftar:"
crontab -l | grep "forecast"
echo ""
echo "Langkah selanjutnya:"
echo "  1. Isi kredensial DB:"
echo "     nano $INSTALL_DIR/.env"
echo ""
echo "  2. Jalankan migration tabel (sekali saja):"
echo "     psql -U <user> -d onlineorder -f $INSTALL_DIR/migrations/001_create_forecast_schema.sql"
echo ""
echo "  3. Test pipeline manual:"
echo "     cd $INSTALL_DIR && venv/bin/python main.py"
