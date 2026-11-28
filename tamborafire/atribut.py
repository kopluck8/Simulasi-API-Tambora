"""Waktu terbakar dan musim dari atribut bidang delineasi (tanpa dependensi berat, dipakai juga workflow areal terbakar)."""
from __future__ import annotations

import datetime as dt

NAMA_BULAN = {"jan": 1, "januari": 1, "january": 1, "feb": 2, "februari": 2, "pebruari": 2, "february": 2, "mar": 3,
              "maret": 3, "march": 3, "apr": 4, "april": 4, "mei": 5, "may": 5, "jun": 6, "juni": 6, "june": 6, "jul": 7,
              "juli": 7, "july": 7, "agu": 8, "ags": 8, "agt": 8, "agus": 8, "agustus": 8, "aug": 8, "august": 8,
              "sep": 9, "sept": 9, "september": 9, "okt": 10, "oktober": 10, "oct": 10, "october": 10, "nov": 11,
              "nop": 11, "november": 11, "nopember": 11, "des": 12, "desember": 12, "dec": 12, "december": 12}


def waktu_shp(asli, tahun_default=None, tol_bulan_hari=3, tol_tanggal_hari=5):
    """Bulan/tanggal terbakar yang dicatat di atribut SHP delineasi (kolom Bulan, Tanggal, Tahun; tidak peka huruf
    besar; Bulan boleh nama Indonesia/Inggris atau angka, Tanggal boleh nomor hari atau tanggal lengkap).
    Mengembalikan dict(bulan 'YYYY-MM', tanggal 'YYYY-MM-DD'|None, awal, akhir) = jendela waktu dengan toleransi,
    atau None bila bulan tidak tercatat."""
    a = {str(k).strip().lower(): v for k, v in (asli or {}).items()}

    def nilai(*nama):
        for n in nama:
            v = a.get(n)
            if v is None:
                continue
            t = str(v).strip()
            if t and t.lower() not in ("none", "null", "nan", "-", "0", "0.0"):
                return t
        return None

    def bulat(t, lo, hi):
        try:
            v = int(float(t))
        except (TypeError, ValueError):
            return None
        return v if lo <= v <= hi else None

    th = bulat(nilai("tahun", "thn", "year"), 1990, 2100) or tahun_default
    b, hari = None, None
    bl = nilai("bulan", "bln", "month")
    if bl:
        k = bl.lower().strip(" .")
        b = NAMA_BULAN.get(k) or NAMA_BULAN.get(k[:3]) or bulat(bl, 1, 12)
    tg = nilai("tanggal", "tgl", "tanggal_kejadian", "tgl_kejadian", "date")
    if tg:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                d = dt.datetime.strptime(tg[:19], fmt)
                th, b, hari = d.year, d.month, d.day
                break
            except ValueError:
                continue
        else:
            hari = bulat(tg, 1, 31)
    if not (th and b):
        return None
    if hari:
        try:
            d0 = dt.datetime(int(th), b, hari)
        except ValueError:
            d0 = None
        if d0 is not None:
            return dict(bulan=f"{int(th):04d}-{b:02d}", tanggal=d0.date().isoformat(),
                        awal=d0 - dt.timedelta(days=tol_tanggal_hari), akhir=d0 + dt.timedelta(days=tol_tanggal_hari + 1))
    awal = dt.datetime(int(th), b, 1)
    akhir = dt.datetime(int(th) + (b == 12), b % 12 + 1, 1)
    return dict(bulan=f"{int(th):04d}-{b:02d}", tanggal=None, awal=awal - dt.timedelta(days=tol_bulan_hari),
                akhir=akhir + dt.timedelta(days=tol_bulan_hari))


def milik_musim(p, musim=None):
    """Fitur bidang areal terbakar milik musim ini? musim None = musim berjalan (bukan bidang rekap tahunan/historis);
    selain itu tahun fitur (properti tahun, atau tahun tanggalnya) = musim."""
    if musim is None:
        return not p.get("historis")
    try:
        return int(p.get("tahun") or str(p.get("tanggal") or "")[:4]) == int(musim)
    except (TypeError, ValueError):
        return False
