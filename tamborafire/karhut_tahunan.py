"""Areal terbakar tahun-tahun sebelumnya (SHP rekap tahunan) dan perbandingan antar tahun.

Folder repo `data/delineasi_tahunan/` (config [delineasi] tahunan): satu file per tahun, zip berisi .shp/.shx/.dbf/.prj
(atau .geojson), dengan tahun di nama file, misalnya `2023_Karhut.zip`. Musim berjalan tetap dari folder Drive
`delineasi`; file tahunan untuk tahun musim berjalan atau sesudahnya diabaikan.

Bulan terbakar per bidang dibaca dari kolom Bulan (nama atau angka), Tanggal, atau kode bidang
R<resort>BA<yy><mm><nomor> (rekap 2023). Zona diseragamkan (ZI/Zona Inti -> Inti, Zri -> Rimba, ZP -> Pemanfaatan, ...);
bidang tanpa kolom zona diberi zona peta zonasi tempat sebagian besar bidang itu berada. Rekap luas per zona dihitung
dari peta zonasi ([kawasan] zonasi), bukan dari kolom SHP, supaya lengkap untuk semua tahun.
Resort ditentukan dari geometri (batas resort di config [kawasan] resort), bukan dari kolom SHP.

Keluaran (lihat `tambah`):
- bidang tiap tahun ikut ditulis di docs/data/areal_terbakar_bidang.geojson (id <tahun>-B001, historis=true, tahun,
  bulan, zona), jadi terbaca Mesin Data Satu Data Tambora (sumber `areal_terbakar` -> Rekap Kejadian Kebakaran Hutan).
  Tanggal bidang tahunan = akhir bulan terbakar bila bulannya tercatat, selain itu 31 Desember (tanggal rekap).
  Atribut baku asli.Bulan, asli.Tahun, asli.Zona, asli.Grid selalu diisi bila ada.
  Pembaca musim berjalan (pemodelan terbalik, peta) melewati fitur historis.
- docs/data/areal_terbakar_tahunan.geojson: gabungan per tahun dan resort (plus di luar kawasan), semua tahun.
- docs/data/areal_terbakar_frekuensi.geojson: berapa tahun suatu tempat di dalam kawasan terbakar.
- status areal_terbakar.json: `per_tahun`, `berulang`, `tahunan`.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import os
import re

from . import delineasi as D

BULAN_ID = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
            "November", "Desember"]
POLA_KODE = re.compile(r"^R\d+BA(\d{2})(\d{2})\d+$", re.I)
_BUANG = {"shape_leng", "shape_area", "shape_length", "objectid", "fid"}
_BAKU = {"bulan": "Bulan", "tahun": "Tahun", "zona": "Zona", "grid": "Grid"}


# ------------------------------------------------------------------ file
def daftar(folder):
    """[(tahun, path)] file rekap tahunan di folder (satu per tahun; .zip, .shp, atau .geojson)."""
    if not folder or not os.path.isdir(folder):
        return []
    out = {}
    for nama in sorted(os.listdir(folder)):
        low = nama.lower()
        if not low.endswith((".zip", ".shp", ".geojson")):
            continue
        m = re.search(r"(?<!\d)(20\d\d)(?!\d)", nama)
        if m:
            out.setdefault(int(m.group(1)), os.path.join(folder, nama))
    return sorted(out.items())


def sidik(*path):
    """Sidik isi folder/file (nama + isi), untuk memicu olah ulang bila file tahunan atau batas resort berubah."""
    h = hashlib.sha1()
    for p in path:
        if not p:
            continue
        isi = [os.path.join(p, n) for n in sorted(os.listdir(p))] if os.path.isdir(p) else [p]
        for f in isi:
            if os.path.isfile(f):
                h.update(os.path.basename(f).encode())
                with open(f, "rb") as b:
                    h.update(hashlib.sha1(b.read()).digest())
    return h.hexdigest()[:12]


# ------------------------------------------------------------------ atribut
def _nilai(a, *nama):
    low = {str(k).strip().lower(): v for k, v in (a or {}).items()}
    for n in nama:
        v = low.get(n)
        if v is None:
            continue
        t = str(v).strip()
        if t and t.lower() not in ("none", "null", "nan", "-"):
            return t
    return None


def bulan_bidang(a, tahun):
    """(bulan 1-12, sumber) dari atribut: kolom Bulan, Tanggal, lalu kode R<n>BA<yy><mm>...; (None, None) bila tidak ada."""
    from .atribut import waktu_shp
    w = waktu_shp(a, tahun)
    if w and int(w["bulan"][:4]) == tahun:
        return int(w["bulan"][5:7]), "kolom Bulan/Tanggal"
    kode = _nilai(a, "kode", "kode_bidang", "id_bidang")
    m = POLA_KODE.match(kode or "")
    if m and 2000 + int(m.group(1)) == tahun and 1 <= int(m.group(2)) <= 12:
        return int(m.group(2)), "kode bidang"
    return None, None


def zona_baku(a):
    """Nama zona seragam (Inti, Rimba, Pemanfaatan, Rehabilitasi, Tradisional, Religi, Khusus) atau None."""
    v = _nilai(a, "zona", "zonasi", "zone")
    if not v:
        return None
    s = re.sub(r"\s+", "", v.lower()).replace("zona", "")
    if s.startswith("z") and len(s) <= 4:          # singkatan ZI, Zri, ZP, Zre, Ztr
        s = s[1:]
    for awal, nama in (("in", "Inti"), ("ri", "Rimba"), ("rel", "Religi"), ("re", "Rehabilitasi"), ("pe", "Pemanfaatan"),
                       ("tr", "Tradisional"), ("kh", "Khusus")):
        if s.startswith(awal):
            return nama
    if s == "i":
        return "Inti"
    if s == "p":
        return "Pemanfaatan"
    return v.strip()


def _asli(a, tahun, bulan, zona):
    """Atribut asli yang berisi (tanpa luas/panjang bentuk, nomor objek, dan koordinat nol), dengan kolom baku Bulan
    (nama bulan Indonesia), Tahun, Zona, Grid yang dibaca Mesin Data Satu Data Tambora. Kolom asli yang hanya beda
    huruf besar dengan kolom baku (mis. `zona`) diganti kolom baku; kolom lain (mis. Zonasi) tetap."""
    out = {}
    for k, v in (a or {}).items():
        low = str(k).strip().lower()
        if low in _BUANG or low in _BAKU:
            continue
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if low in ("x", "y") and isinstance(v, (int, float)) and v == 0:
            continue
        out[k] = D._aman(v)
        if len(out) >= 12:
            break
    if zona:
        out["Zona"] = zona
    grid = _nilai(a, "grid")
    if grid:
        out["Grid"] = grid[:-2] if grid.endswith(".0") else grid
    if bulan:
        out["Bulan"] = BULAN_ID[bulan - 1]
    out["Tahun"] = str(tahun)
    return out


def tanggal_bidang(tahun, bulan):
    """(tanggal ISO, asal) bidang tahunan: akhir bulan terbakar bila diketahui, selain itu 31 Desember."""
    if bulan:
        return f"{tahun}-{bulan:02d}-{calendar.monthrange(tahun, bulan)[1]:02d}", "akhir bulan terbakar (rekap tahunan)"
    return f"{tahun}-12-31", "rekap tahunan (31 Desember, bulan tidak tercatat)"


# ------------------------------------------------------------------ baca
def baca_tahun(tahun, path):
    """Bidang satu tahun: list dict(g UTM, tahun, bulan, bulan_sumber, zona, grid, lokasi, asli, fid, lapis, file).
    Zip dibaca dari salinan di folder sementara (delineasi.baca_file membongkar zip di sebelah filenya)."""
    import shutil
    import tempfile
    if path.lower().endswith(".zip"):
        with tempfile.TemporaryDirectory() as tmp:
            salin = os.path.join(tmp, os.path.basename(path))
            shutil.copyfile(path, salin)
            rows, pesan = D.baca_file(salin, atribut=True)
    else:
        rows, pesan = D.baca_file(path, atribut=True)
    out = []
    for r in rows:
        g = r["g"]
        if g is None or g.is_empty or g.area < 1.0:
            continue
        a = r["atribut"]
        b, bs = bulan_bidang(a, tahun)
        z = zona_baku(a)
        out.append(dict(g=g, tahun=tahun, bulan=b, bulan_sumber=bs, zona=z, grid=_nilai(a, "grid"),
                        lokasi=_nilai(a, "lokasi", "nama_lokasi", "blok"), asli=_asli(a, tahun, b, z),
                        fid=r["fid"], lapis=r["lapis"], file=os.path.basename(path)))
    return out, pesan


def dari_bidang(daftar_bidang, tahun):
    """Bidang musim berjalan dari delineasi.bidang(..., baris=True) -> baris rekap (g, tahun, bulan, zona)."""
    out = []
    for b in daftar_bidang or []:
        a = b.get("asli") or {}
        m, ms = bulan_bidang(a, tahun)
        out.append(dict(g=b["g"], tahun=tahun, bulan=m, bulan_sumber=ms, zona=zona_baku(a)))
    return out


def bidang_musim(path, tahun=None):
    """Bidang musim berjalan dari areal_terbakar_bidang.geojson (fitur bukan historis; tahun = tahun tanggalnya)."""
    if not path or not os.path.exists(path):
        return []
    from shapely.geometry import shape
    ubah = D._ke_utm(4326)
    out = []
    for f in json.load(open(path, encoding="utf-8")).get("features", []):
        p = f.get("properties") or {}
        if p.get("historis"):
            continue
        th = tahun_fitur(p)
        if tahun is not None and th != tahun:
            continue
        g = D._poligon(ubah(shape(f["geometry"])))
        if g is None or g.is_empty:
            continue
        a = p.get("asli") or {}
        b, bs = bulan_bidang(a, th) if th else (None, None)
        out.append(dict(g=g, tahun=th, bulan=b, bulan_sumber=bs, zona=zona_baku(a), props=p))
    return out


def tahun_fitur(p):
    """Tahun musim suatu fitur bidang: properti `tahun`, atau tahun tanggal delineasinya."""
    try:
        return int(p.get("tahun") or str(p.get("tanggal") or "")[:4])
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ olah
def _ha(g):
    return 0.0 if g is None or g.is_empty else g.area / 1e4


def baca_zonasi(path):
    """Peta zonasi -> [(nama zona baku, gabungan UTM)] urut luas, atau [] bila tidak ada."""
    if not path or not os.path.exists(path):
        return []
    per = {}
    for p, g in D.batas(path):
        z = p.get("zona") or zona_baku(p)
        if z and g is not None and not g.is_empty:
            per.setdefault(z, []).append(g)
    return sorted(((z, _gabung(gs)) for z, gs in per.items()), key=lambda x: -x[1].area)


def zona_peta(g, zonasi):
    """Zona peta zonasi tempat sebagian besar geometri g berada, atau None."""
    best = max(((g.intersection(zg).area, z) for z, zg in zonasi), default=(0.0, None))
    return best[1] if best[0] > 0 else None


def _gabung(geoms):
    import shapely
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    return shapely.unary_union(geoms).buffer(0) if geoms else None


def _geom(g, ke_wgs, sederhana_m=3.0, desimal=5):
    """Geometri GeoJSON WGS84 ringkas untuk peta (disederhanakan di UTM, koordinat 5 desimal = +-1 m)."""
    m = D._geojson(g.simplify(sederhana_m, preserve_topology=True), ke_wgs)

    def bulat(c):
        return [round(c[0], desimal), round(c[1], desimal)] if isinstance(c[0], float) else [bulat(x) for x in c]
    m["coordinates"] = bulat(m["coordinates"])
    return m


def fitur_bidang(rows, tn, resort, ke_wgs, zonasi=()):
    """Fitur GeoJSON bidang tahunan (format sama dengan delineasi.bidang, plus tahun, bulan, zona, historis).
    Bidang tanpa kolom zona diberi zona peta zonasi (zona_sumber 'peta zonasi'), juga di asli.Zona untuk Mesin Data."""
    fitur = []
    for i, b in enumerate(rows, 1):
        g = b["g"]
        a = g.area
        di_tn = g.intersection(tn).area / a if a else 0.0
        ov = max(((g.intersection(rg).area, p["nama"]) for p, rg in resort), default=(0.0, None))
        tgl, asal = tanggal_bidang(b["tahun"], b["bulan"])
        zona, zs = b["zona"], "atribut SHP" if b["zona"] else None
        if not zona and zonasi:
            zona = zona_peta(g, zonasi)
            if zona:
                zs = "peta zonasi"
                b["asli"]["Zona"] = zona
        props = dict(id=f"{b['tahun']}-B{i:03d}", tahun=b["tahun"], historis=True, bulan=b["bulan"],
                     bulan_sumber=b["bulan_sumber"], zona=zona, zona_sumber=zs, lokasi=b["lokasi"],
                     luas_ha=round(a / 1e4, 2), resort=ov[1] if ov[0] > 0 else None, tn_persen=round(100.0 * di_tn, 1),
                     luar_kawasan=di_tn < 0.5, tanggal=tgl, asal_tanggal=asal,
                     file=b["file"], lapis=b["lapis"], fid=b["fid"], asli=b["asli"])
        fitur.append(dict(type="Feature", geometry=D._geojson(g, ke_wgs), properties={k: v for k, v in props.items() if v is not None}))
    return fitur


def rekap_tahun(tahun, rows, tn, resort, sumber, zonasi=()):
    """Ringkasan satu tahun dari bidang (rows berisi g, bulan, zona). Luas per zona dari peta zonasi bila ada,
    selain itu dari kolom zona SHP. Mengembalikan (ringkasan, gabungan UTM)."""
    geoms = [r["g"] for r in rows]
    u = _gabung(geoms)
    di_tn = u.intersection(tn) if u is not None else None
    luas_tn = _ha(tn)
    out = dict(tahun=tahun, sumber=sumber, jumlah_bidang=len(rows), terbakar_ha=round(_ha(di_tn), 1),
               luar_kawasan_ha=round(_ha(u.difference(tn)) if u is not None else 0.0, 1),
               persen_kawasan=round(_ha(di_tn) / luas_tn * 100, 2) if luas_tn else None,
               tumpang_dalam_tahun_ha=round(max(0.0, sum(g.area for g in geoms) / 1e4 - _ha(u)), 1),
               bidang_bulan=sum(1 for r in rows if r.get("bulan")))
    out["resort"] = []
    for p, rg in resort:
        h = _ha(u.intersection(rg)) if u is not None else 0.0
        out["resort"].append(dict(nama=p["nama"], kode=p.get("kode"), luas_ha=round(_ha(rg), 1), terbakar_ha=round(h, 1),
                                  persen=round(h / _ha(rg) * 100, 1) if _ha(rg) else None))
    # luas baru per bulan di dalam kawasan (urut bulan; tempat yang terbakar lagi di bulan berikutnya tidak dihitung dua kali)
    per_bulan, sudah = [], None
    for m in range(1, 13):
        um = _gabung([r["g"] for r in rows if r.get("bulan") == m])
        if um is None:
            continue
        um = um.intersection(tn)
        baru = um if sudah is None else um.difference(sudah)
        per_bulan.append(dict(bulan=m, nama=BULAN_ID[m - 1], baru_ha=round(_ha(baru), 1),
                              bidang=sum(1 for r in rows if r.get("bulan") == m)))
        sudah = um if sudah is None else _gabung([sudah, um])
    out["bulan"] = per_bulan
    tanpa = [r["g"] for r in rows if not r.get("bulan")]
    out["bidang_tanpa_bulan"] = len(tanpa)
    if tanpa:
        ut = _gabung(tanpa).intersection(tn)
        out["tanpa_bulan_ha"] = round(_ha(ut if sudah is None else ut.difference(sudah)), 1)
    if zonasi:
        out["zona_sumber"] = "peta zonasi"
        out["zona"] = []
        for z, zg in zonasi:
            h = _ha(u.intersection(zg)) if u is not None else 0.0
            out["zona"].append(dict(nama=z, luas_ha=round(_ha(zg), 1), terbakar_ha=round(h, 1),
                                    persen=round(h / _ha(zg) * 100, 1) if _ha(zg) else None))
        out["zona"].sort(key=lambda x: -x["terbakar_ha"])
    else:
        out["zona_sumber"] = "kolom zona SHP"
        zona = {}
        for r in rows:
            zona.setdefault(r.get("zona") or "Tidak tercatat", []).append(r["g"])
        out["zona"] = sorted(([dict(nama=k, terbakar_ha=round(_ha(_gabung(v).intersection(tn)), 1), bidang=len(v))
                               for k, v in zona.items()]), key=lambda x: -x["terbakar_ha"])
    return out, u


def frekuensi(per_tahun_geom, tn, resort, ke_wgs, sederhana_m=8.0, min_bagian_m2=500.0, zonasi=()):
    """Berapa tahun tiap tempat di dalam kawasan terbakar (tumpang susun vektor, luas tepat).
    per_tahun_geom = {tahun: gabungan UTM}. Mengembalikan (ringkasan, geojson poligon per kelas 'k kali'; serpihan
    < min_bagian_m2 tidak digambar)."""
    import shapely
    tahun = sorted(th for th, g in per_tahun_geom.items() if g is not None and not g.is_empty)
    n = len(tahun)
    minimal = [None] * (n + 2)                 # minimal[k] = terbakar sedikitnya k kali
    for th in tahun:
        G = per_tahun_geom[th].intersection(tn)
        for k in range(n, 0, -1):
            tambah = G if k == 1 else (minimal[k - 1].intersection(G) if minimal[k - 1] is not None else None)
            if tambah is not None and not tambah.is_empty:
                minimal[k] = tambah if minimal[k] is None else _gabung([minimal[k], tambah])
    tepat = []
    for k in range(1, n + 1):
        g = minimal[k]
        if g is not None and minimal[k + 1] is not None:
            g = g.difference(minimal[k + 1])
        tepat.append(D._poligon(g) if g is not None and not g.is_empty else None)
    luas_tn = _ha(tn)
    pernah = minimal[1]
    ring = dict(tahun=tahun, metode="tumpang susun vektor gabungan bidang tiap tahun, di dalam kawasan",
                kelas=[dict(kali=k, ha=round(_ha(g), 1)) for k, g in enumerate(tepat, 1)],
                pernah_ha=round(_ha(pernah), 1), tidak_pernah_ha=round(luas_tn - _ha(pernah), 1),
                persen_kawasan_pernah=round(_ha(pernah) / luas_tn * 100, 1) if luas_tn else None)
    ring["resort"] = []
    for p, rg in resort:
        luas = _ha(rg)
        kel = [round(_ha(g.intersection(rg)), 1) if g is not None else 0.0 for g in tepat]
        ring["resort"].append(dict(nama=p["nama"], kode=p.get("kode"), luas_ha=round(luas, 1), kali_ha=kel,
                                   pernah_ha=round(sum(kel), 1), pernah_persen=round(sum(kel) / luas * 100, 1) if luas else None,
                                   dua_kali_lebih_ha=round(sum(kel[1:]), 1)))
    if zonasi:
        ring["zona"] = []
        for z, zg in zonasi:
            luas = _ha(zg)
            kel = [round(_ha(g.intersection(zg)), 1) if g is not None else 0.0 for g in tepat]
            ring["zona"].append(dict(nama=z, luas_ha=round(luas, 1), kali_ha=kel, pernah_ha=round(sum(kel), 1),
                                     pernah_persen=round(sum(kel) / luas * 100, 1) if luas else None,
                                     dua_kali_lebih_ha=round(sum(kel[1:]), 1)))
    # tumpang antar tahun di dalam kawasan: ha[i][j] = terbakar pada tahun i dan tahun j
    di_tn = [per_tahun_geom[t].intersection(tn) for t in tahun]
    ring["tumpang"] = dict(tahun=tahun, ha=[[round(_ha(a.intersection(b)), 1) for b in di_tn] for a in di_tn])
    fitur = []
    for k, g in enumerate(tepat, 1):
        if g is None:
            continue
        tampak = D._poligon(shapely.unary_union([x for x in getattr(g, "geoms", [g]) if x.area >= min_bagian_m2]))
        if tampak is None or tampak.is_empty:      # untuk peta saja; luas kelas tetap dari geometri utuh
            continue
        fitur.append(dict(type="Feature", geometry=_geom(tampak, ke_wgs, sederhana_m),
                          properties=dict(kali=k, ha=round(_ha(g), 1), tahun=f"{tahun[0]}–{tahun[-1]}")))
    return ring, dict(type="FeatureCollection", features=fitur)


def gabungan_geojson(per_tahun_geom, tn, resort, ke_wgs):
    """Gabungan per tahun dan resort (plus di luar kawasan), WGS84."""
    fitur = []
    for th, u in sorted(per_tahun_geom.items()):
        if u is None or u.is_empty:
            continue
        for p, rg in resort:
            bag = D._poligon(u.intersection(rg))
            if bag is not None and _ha(bag) >= 0.01:
                fitur.append(dict(type="Feature", geometry=_geom(bag, ke_wgs),
                                  properties=dict(tahun=th, resort=p["nama"], luas_ha=round(_ha(bag), 1))))
        luar = D._poligon(u.difference(tn))
        if luar is not None and _ha(luar) >= 0.01:
            fitur.append(dict(type="Feature", geometry=_geom(luar, ke_wgs),
                              properties=dict(tahun=th, resort=None, luar_kawasan=True, luas_ha=round(_ha(luar), 2))))
    return dict(type="FeatureCollection", features=fitur)


def tambah(hasil, gb, tn_path, resort_path, folder, musim_rows=None, musim=None,
           tahunan_path="docs/data/areal_terbakar_tahunan.geojson",
           frekuensi_path="docs/data/areal_terbakar_frekuensi.geojson", zonasi_path=None, root=None, log=print):
    """Tambahkan tahun-tahun sebelumnya ke keluaran delineasi musim berjalan.

    hasil: ringkasan musim berjalan (delineasi.olah) -> ditambah per_tahun, berulang, tahunan.
    gb: GeoJSON bidang musim berjalan -> fitur bidang tahunan ditambahkan (fitur historis lama dibuang dulu).
    musim_rows: bidang musim berjalan (dari_bidang/bidang_musim); musim: tahun musim berjalan."""
    from pyproj import Transformer
    ke_wgs = lambda g, t=Transformer.from_crs(D.UTM, 4326, always_xy=True): D._transform(t, g)
    rel = (lambda p: os.path.relpath(p, root)) if root else (lambda p: p)
    tn = D.batas(tn_path)[0][1]
    resort = D.batas(resort_path)
    zonasi = baca_zonasi(zonasi_path)
    gb["features"] = [f for f in gb.get("features", []) if not (f.get("properties") or {}).get("historis")]
    if musim is None:
        musim = int(str(hasil.get("awal_musim") or hasil.get("tanggal") or "0")[:4] or 0) or None
    per_tahun, geom, pesan = [], {}, []
    for th, p in daftar(folder):
        if musim is not None and th >= musim:
            pesan.append(f"{os.path.basename(p)}: tahun {th} = musim berjalan atau sesudahnya, diabaikan "
                         "(musim berjalan dari folder Drive delineasi).")
            continue
        rows, ps = baca_tahun(th, p)
        pesan += [f"{os.path.basename(p)}: {x}" for x in ps]
        if not rows:
            pesan.append(f"{os.path.basename(p)}: tidak ada poligon.")
            continue
        r, u = rekap_tahun(th, rows, tn, resort, f"rekap tahunan {os.path.basename(p)}", zonasi)
        per_tahun.append(r)
        geom[th] = u
        gb["features"] += fitur_bidang(rows, tn, resort, ke_wgs, zonasi)
        log(f"tahun {th}: {len(rows)} bidang, {r['terbakar_ha']} ha di kawasan ({r['persen_kawasan']}%), "
            f"bulan tercatat di {r['bidang_bulan']} bidang")
    if musim_rows and musim:
        r, u = rekap_tahun(musim, musim_rows, tn, resort, "delineasi musim berjalan (folder Drive delineasi)", zonasi)
        r["musim_berjalan"] = True
        per_tahun.append(r)
        geom[musim] = u
    # tempat yang sudah pernah terbakar pada tahun-tahun sebelumnya dalam catatan
    for i, r in enumerate(per_tahun):
        g = geom[r["tahun"]].intersection(tn)
        lalu = geom.get(r["tahun"] - 1)
        if lalu is not None:
            r["terbakar_juga_tahun_lalu_ha"] = round(_ha(g.intersection(lalu)), 1)
        dulu = _gabung([geom[x["tahun"]] for x in per_tahun[:i]])
        if dulu is not None:
            h = _ha(g.intersection(dulu))
            r["pernah_terbakar_sebelumnya_ha"] = round(h, 1)
            r["pernah_terbakar_sebelumnya_persen"] = round(h / _ha(g) * 100, 1) if _ha(g) else None
    hasil["per_tahun"] = per_tahun
    frek = None
    if len(geom) >= 2:
        ring, gj_frek = frekuensi(geom, tn, resort, ke_wgs, zonasi=zonasi)
        hasil["berulang"] = ring
        _tulis(frekuensi_path, gj_frek)
        frek = rel(frekuensi_path)
    else:
        hasil.pop("berulang", None)
    _tulis(tahunan_path, gabungan_geojson(geom, tn, resort, ke_wgs))
    hasil["tahunan"] = dict(folder=rel(folder) if folder else None, sidik=sidik(folder), tahun=sorted(geom),
                            file=rel(tahunan_path), frekuensi=frek,
                            zonasi=rel(zonasi_path) if zonasi else None, peringatan=pesan)
    return hasil, gb


def _tulis(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
