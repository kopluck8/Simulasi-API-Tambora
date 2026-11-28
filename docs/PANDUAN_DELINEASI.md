# Panduan unggah delineasi areal terbakar

Delineasi manual areal terbakar (misalnya tiap 5 hari) cukup diunggah ke Google Drive. GitHub Actions membacanya,
menghitung luas per resort, lalu memperbarui:

- **Peta Areal Terbakar**: <https://kopluck8.github.io/Simulasi-API-Tambora/peta_terbakar.html>
- **Rekap areal terbakar** di dashboard Satu Data Tambora (tema Kebakaran Hutan dan beranda)

Tidak ada izin Google baru: alur ini memakai penghubung Drive yang sama dengan update landscape
([PANDUAN_GOOGLE_DRIVE.md](PANDUAN_GOOGLE_DRIVE.md)).

## Cara unggah

1. Buka folder Drive **Simulasi API Tambora → delineasi**. Folder `delineasi` dibuat otomatis oleh workflow.
2. Unggah satu file **.zip** per delineasi, berisi `.shp`, `.shx`, `.dbf`, dan `.prj` (dari QGIS/ArcGIS: kompres
   keempat file itu menjadi satu zip).
3. Tulis **tanggal delineasi di nama file**, misalnya `delineasi_2026-10-30.zip`, `20261030.zip`, atau
   `areal terbakar 30okt2026.zip`. Bila nama file tanpa tanggal, dipakai nama subfolder, lalu tanggal unggah.

Yang juga diterima: `.shp/.shx/.dbf/.prj` lepas dengan nama sama, `.geojson`, dan subfolder per tanggal.
Sistem koordinat bebas (UTM 50S, WGS84, dan lainnya) asalkan ada `.prj`. Hanya poligon yang dihitung.

## Isi file

- File boleh berisi **seluruh areal terbakar sampai tanggal itu** atau **hanya areal baru** sejak delineasi
  sebelumnya. Semua delineasi sejak awal musim digabung, jadi bagian yang tumpang tindih tidak terhitung dua kali.
- Luas dihitung di UTM 50S. Yang di luar batas TN dicatat terpisah ("di luar kawasan").
- Delineasi sebelum awal musim (20 Februari, kebakaran pertama 2026) diabaikan, sehingga musim baru mulai dari nol tanpa
  perlu menghapus file lama. Tanggalnya diatur di `awal_musim` bagian `[delineasi]` di
  [`config/tambora.toml`](../config/tambora.toml); setelah diubah, rekap dihitung ulang otomatis.
- **Satu poligon = satu bidang.** Bidang yang bersebelahan atau tumpang tindih **tidak digabung**: masing-masing
  tampil dengan luasnya sendiri, karena bidang bersebelahan bisa terbakar pada bulan berbeda. Waktu terbakar tiap
  bidang ditentukan dari jam titik panas yang jatuh di bidang itu (tab Asal Api). Poligon yang dikirim lagi di file
  lebih baru (bentuknya hampir sama, IoU ≥ 0,9) dianggap bidang yang sama, jadi tidak dobel.
- **Kolom Bulan / Tanggal (opsional).** Bila atribut SHP punya kolom `Bulan` (nama bulan, mis. `Agustus`, atau angka
  `8`), `Tanggal` (nomor hari atau tanggal lengkap), dan `Tahun`, isinya dipakai sebagai petunjuk: bila di sekitar
  bidang ada titik panas dari beberapa bulan, titik panas pada bulan itu (±3 hari; tanggal ±5 hari) yang menentukan
  waktu terbakar bidang. Bila tidak ada titik panas pada bulan itu, waktu tetap dari titik panas terdekat dan bidang
  ditandai "berbeda" di peta, supaya bisa dicek. Bidang tanpa titik panas sama sekali diwarnai menurut bulan di SHP.
- Untuk memperbaiki delineasi: ganti atau hapus file yang salah. Bila tiap file selalu kumulatif dan koreksi yang
  memperkecil areal harus ikut terpakai, ubah `mode = "terbaru"` di [`config/tambora.toml`](../config/tambora.toml).

## Kapan tampil

Workflow **Areal terbakar (delineasi manual)** memeriksa folder setiap jam dan hanya mengolah bila ada file yang
berubah. Untuk memperbarui saat itu juga: tab **Actions → Areal terbakar (delineasi manual) → Run workflow**.

Hasilnya disimpan di repo: [`docs/status/areal_terbakar.json`](status/areal_terbakar.json) (rekap per resort dan
riwayat per delineasi), [`docs/data/areal_terbakar.geojson`](data/areal_terbakar.geojson) (poligon gabungan per
tanggal dan resort, untuk rekap luas), dan [`docs/data/areal_terbakar_bidang.geojson`](data/areal_terbakar_bidang.geojson)
(bidang apa adanya dengan atribut asli dan FID rekaman SHP, bisa dibuka di QGIS/ArcGIS). Waktu terbakar tiap bidang
bisa diunduh sebagai GeoJSON/CSV dari tab Asal Api.

## Rekap tahun-tahun sebelumnya

Areal terbakar tahun yang sudah lewat (rekap tahunan, satu SHP per tahun) **tidak** ditaruh di folder Drive `delineasi`,
karena folder itu khusus musim berjalan. Simpan zip SHP-nya di repo, folder
[`data/delineasi_tahunan/`](../data/delineasi_tahunan), dengan tahun di nama file (`2023_Karhut.zip`, `2024_Karhut.zip`, ...).
Isi zip sama seperti delineasi biasa (.shp, .shx, .dbf, .prj). Kolom yang dibaca bila ada:

| Kolom | Dipakai untuk |
|---|---|
| `Bulan` (nama atau angka) atau `Tanggal` | bulan terbakar; rekap 2023 memakai kode bidang `R<resort>BA<yy><mm>...` |
| `Zonasi`/`Zona` (ZI, Zri, ZP, Zona Rimba, ...) | zona bidang; bila kosong diambil dari peta zonasi |
| `Grid`, `lokasi` | ikut ke Rekap Kejadian Kebakaran Hutan (Satu Data) |

Resort selalu ditentukan dari letak bidang pada batas 7 resort, bukan dari kolom `Resort` di SHP. Setelah zip di-commit,
workflow areal terbakar mengolah ulang dalam satu jam. Hasilnya: pilihan tahun dan tampilan **Terbakar berulang** di
[peta areal terbakar](peta_terbakar.html), `per_tahun` dan `berulang` di rekap JSON, bidang tahun itu di file bidang
(dengan `historis: true`), serta [`areal_terbakar_tahunan.geojson`](data/areal_terbakar_tahunan.geojson) dan
[`areal_terbakar_frekuensi.geojson`](data/areal_terbakar_frekuensi.geojson).

Selama folder masih kosong, dashboard menampilkan estimasi Sentinel-2 seperti sebelumnya.

## Kalau angka tidak berubah

- Buka peta areal terbakar, lalu lihat **Catatan pengolahan** di bawah panel kiri: file tanpa `.prj`, bukan
  poligon, atau di luar musim tercatat di sana.
- Cek log workflow di tab **Actions**. Pesan Google Drive sama dengan tabel di
  [PANDUAN_GOOGLE_DRIVE.md](PANDUAN_GOOGLE_DRIVE.md#kalau-gagal).
