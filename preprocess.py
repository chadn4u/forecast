import pandas as pd
import glob
import os

INPUT_FOLDER = 'data_parquet'
OUTPUT_FOLDER = 'data_clean'

if not os.path.exists(OUTPUT_FOLDER):
    os.makedirs(OUTPUT_FOLDER)

def clean_data(file_path):
    store_name = os.path.basename(file_path).replace('.parquet', '')
    print(f"🧹 Cleaning: {store_name}...")
    
    df = pd.read_parquet(file_path)
    if df.empty: return
    
    # 1. Pastikan format tanggal
    df['ds'] = pd.to_datetime(df['ds'])
    
    # Filter: Hanya proses SKU yang punya jualan > 5 kali biar gak menuh-menuhin RAM
    # Barang yang jarang laku banget gak akan akurat pake AI, mending pake manual stok
    sku_counts = df.groupby('prod_cd').size()
    active_skus = sku_counts[sku_counts > 5].index
    df = df[df['prod_cd'].isin(active_skus)]

    if df.empty:
        print(f"⚠️ Skip {store_name}: Tidak ada SKU yang cukup aktif.")
        return

    # 2. Buat Master Range Tanggal
    start_date = df['ds'].min()
    end_date = df['ds'].max()
    full_range = pd.date_range(start=start_date, end=end_date, freq='D')
    
    # 3. Zero Padding pake cara cerdas (MultiIndex)
    # Ini jauh lebih cepet daripada looping for sku in all_skus
    all_skus = df['prod_cd'].unique()
    index_names = ['prod_cd', 'ds']
    full_index = pd.MultiIndex.from_product([all_skus, full_range], names=index_names)
    
    final_df = df.set_index(['prod_cd', 'ds']).reindex(full_index).reset_index()
    
    # 4. Isi yang kosong (Zero untuk Qty, ffill untuk Price)
    final_df['y'] = final_df['y'].fillna(0)
    
    # Sorting dulu sebelum ffill harga supaya gak ketuker antar produk
    final_df = final_df.sort_values(['prod_cd', 'ds'])
    final_df['price'] = final_df.groupby('prod_cd')['price'].ffill()
    final_df['price'] = final_df.groupby('prod_cd')['price'].bfill() # jaga-jaga kalau harga di depan kosong

    # 5. Tambah Fitur Kalender
    final_df['dow'] = final_df['ds'].dt.dayofweek
    final_df['is_weekend'] = final_df['dow'].isin([5, 6]).astype(int)
    final_df['day'] = final_df['ds'].dt.day
    final_df['month'] = final_df['ds'].dt.month
    
    # Fitur Gajian (Indo banget: 25 s/d akhir bulan)
    final_df['is_payday'] = final_df['day'].apply(lambda x: 1 if x >= 25 else 0)
    
    # 6. Simpan
    output_path = f"{OUTPUT_FOLDER}/{store_name}_clean.parquet"
    final_df.to_parquet(output_path, index=False)
    print(f"✅ {store_name} Done. Rows: {len(final_df)}")

# Jalankan
files = glob.glob(f"{INPUT_FOLDER}/*.parquet")
for f in files:
    try:
        clean_data(f)
    except Exception as e:
        print(f"❌ Gagal di file {f}: {e}")

print("\n✨ Data udah bersih dan Full-Calendar (Zero Padded)!")