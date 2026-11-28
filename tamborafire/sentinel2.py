"""Ambil citra Sentinel-2 L2A terbaru untuk AOI dan buat komposit 'pengamatan cerah terakhir'.

Sumber STAC tanpa akun: Microsoft Planetary Computer (bawaan, URL ditandatangani otomatis)
atau Element84 Earth Search (AWS).

Offset BOA: citra L2A baseline 04.00 ke atas (sejak 25 Jan 2022) menyimpan DN = reflektan x 10000 + 1000.
Planetary Computer menyajikan DN asli ESA (offset masih ada); Earth Search v1 sudah mengurangkannya.
Landscape dasar 2026 (s2_median, NDVI Juni-Juli, batas kelas K1-K4 0,317/0,593/0,781) dibuat dari Earth Search,
jadi TANPA offset. Komposit yang dibandingkan dengan batas kelas itu (`tambora dasar-tahun`) memakai
harmonisasi=True. Update mingguan memakai DN apa adanya: dNBR dibandingkan antarjendela dari sumber yang sama dan
dikoreksi median lokal per blok, jadi offset-nya saling meniadakan.
"""
from __future__ import annotations

import datetime as dt
import time

import numpy as np
import requests

SRC = {
    "planetary": dict(url="https://planetarycomputer.microsoft.com/api/stac/v1/search", coll="sentinel-2-l2a",
                      bands=dict(b04="B04", b08="B08", b12="B12", scl="SCL"), cloud="eo:cloud_cover"),
    "earthsearch": dict(url="https://earth-search.aws.element84.com/v1/search", coll="sentinel-2-l2a",
                        bands=dict(b04="red", b08="nir", b12="swir22", scl="scl"), cloud="eo:cloud_cover"),
}
CLEAR_SCL = {4, 5, 6}          # vegetasi, tanah, air; tolak awan/bayangan/cirrus/unclassified
CLOUD_SCL = {3, 8, 9, 10}      # bayangan, awan sedang/tebal, cirrus (diperlebar 3 piksel)


def _bbox_ll(cfg):
    from pyproj import Transformer
    a = cfg["aoi"]
    t = Transformer.from_crs(a["epsg"], 4326, always_xy=True)
    xs, ys = t.transform([a["west"], a["east"], a["west"], a["east"]], [a["south"], a["south"], a["north"], a["north"]])
    return [min(xs), min(ys), max(xs), max(ys)]


def search(cfg, end: dt.date, days: int, source="planetary", max_cloud=70, start: dt.date | None = None):
    s = SRC[source]
    start = start or end - dt.timedelta(days=days)
    body = {"collections": [s["coll"]], "bbox": _bbox_ll(cfg), "limit": 200,
            "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z",
            "query": {s["cloud"]: {"lt": max_cloud}}}
    r = requests.post(s["url"], json=body, timeout=120)
    r.raise_for_status()
    feats = r.json()["features"]
    feats.sort(key=lambda f: f["properties"]["datetime"])
    return feats


_tokens = {}


def _sign(href, source):
    if source != "planetary":
        return href
    acct = href.split("//")[1].split(".")[0]
    cont = href.split(".net/")[1].split("/")[0]
    key = acct + "/" + cont
    tok = _tokens.get(key)
    if not tok or tok[1] < time.time() + 300:
        r = requests.get(f"https://planetarycomputer.microsoft.com/api/sas/v1/token/{acct}/{cont}", timeout=60)
        r.raise_for_status()
        d = r.json()
        _tokens[key] = tok = (d["token"], time.time() + 3000)
    return href + "?" + tok[0]


def _read_to_grid(href, cfg, resampling):
    import rasterio
    from rasterio.warp import reproject, Resampling
    from rasterio.transform import from_origin
    a = cfg["aoi"]
    res = float(a["res"])
    nx, ny = int((a["east"] - a["west"]) / res), int((a["north"] - a["south"]) / res)
    tr = from_origin(a["west"], a["north"], res, res)
    out = np.zeros((ny, nx), np.float32)
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_MAX_RETRY="4", GDAL_HTTP_RETRY_DELAY="2"):
        with rasterio.open(href) as src:
            reproject(rasterio.band(src, 1), out, dst_transform=tr, dst_crs=f"EPSG:{a['epsg']}",
                      resampling=getattr(Resampling, resampling), src_nodata=0, dst_nodata=0)
    return out


def latest_clear_composite(cfg, items, source="planetary", log=print):
    """Untuk tiap piksel: nilai dari pengamatan cerah paling baru. Mengembalikan dict b04,b08,b12 (NaN
    bila tidak pernah cerah), tanggal pengamatan (hari sejak 1970) dan daftar citra yang dipakai."""
    s = SRC[source]
    comp = None
    used = []
    for f in items:  # urut lama -> baru, yang baru menimpa
        assets = f["assets"]
        try:
            scl = _read_to_grid(_sign(assets[s["bands"]["scl"]]["href"], source), cfg, "nearest")
            clear = np.isin(scl.astype(np.int16), list(CLEAR_SCL))
            if clear.sum() == 0:
                continue
            bands = {k: _read_to_grid(_sign(assets[v]["href"], source), cfg,
                                      "nearest" if k == "b12" else "bilinear")
                     for k, v in s["bands"].items() if k != "scl"}
        except Exception as e:  # satu citra gagal tidak menghentikan update
            log(f"lewati {f['id']}: {e}")
            continue
        if comp is None:
            comp = {k: np.full(scl.shape, np.nan, np.float32) for k in bands}
            comp["hari"] = np.full(scl.shape, -1, np.int32)
        ok = clear & (bands["b08"] > 0)
        d = dt.date.fromisoformat(f["properties"]["datetime"][:10])
        for k in bands:
            comp[k][ok] = bands[k][ok]
        comp["hari"][ok] = (d - dt.date(1970, 1, 1)).days
        used.append(f["id"])
        log(f"pakai {f['id']} ({ok.mean() * 100:.0f}% AOI cerah)")
    if comp is None:
        raise RuntimeError("Tidak ada citra cerah di jendela waktu ini.")
    return comp, used


def offset_boa(f, source="planetary"):
    """Offset BOA yang masih ada di DN citra (1000 atau 0). Baseline >= 04.00 menambah 1000, kecuali item sudah
    diharmonisasi (Earth Search v1: properti earthsearch:boa_offset_applied). Tanpa properti baseline: Planetary
    Computer dilihat dari tanggal (baseline 04.00 sejak 25 Jan 2022), Earth Search dianggap sudah tanpa offset."""
    p = f.get("properties", {})
    if p.get("earthsearch:boa_offset_applied") is True:
        return 0.0
    try:
        pb = float(p.get("s2:processing_baseline"))
    except (TypeError, ValueError):
        pb = None
    if pb is None:
        if source != "planetary" or p.get("earthsearch:boa_offset_applied") is not None:
            return 0.0 if p.get("earthsearch:boa_offset_applied") is not False else 1000.0
        return 1000.0 if str(p.get("datetime", ""))[:10] >= "2022-01-25" else 0.0
    return 1000.0 if pb >= 4.0 else 0.0


def tanpa_ganda(items):
    """Satu item per akuisisi. Planetary Computer bisa memuat dua versi pemrosesan untuk satu akuisisi (versi asli dan
    olahan ulang Collection-1); yang dipakai versi baseline/olahan terbaru. Kunci: satelit + petak MGRS + waktu."""
    pilih, urut = {}, []
    for f in items:
        p = f.get("properties", {})
        petak = p.get("s2:mgrs_tile") or "".join(str(p.get(k, "")) for k in ("mgrs:utm_zone", "mgrs:latitude_band", "mgrs:grid_square"))
        kunci = (p.get("platform", ""), petak, str(p.get("datetime", ""))[:19]) if petak else f.get("id")
        try:
            pb = float(p.get("s2:processing_baseline") or 0)
        except (TypeError, ValueError):
            pb = 0.0
        versi = (pb, str(p.get("s2:generation_time") or p.get("updated") or ""), str(f.get("id")))
        if kunci not in pilih:
            urut.append(kunci)
            pilih[kunci] = (versi, f)
        elif versi > pilih[kunci][0]:
            pilih[kunci] = (versi, f)
    return [pilih[k][1] for k in urut]


def median_composite(cfg, items, source="planetary", slots=6, log=print, batas_hari=None, indeks=("ndvi", "nbr"),
                     harmonisasi=False):
    """Median NDVI dan NBR dari semua pengamatan cerah dalam jendela (maks. `slots` terakhir per piksel).
    Lebih tahan derau, sisa awan, dan bayangan dibanding satu pengamatan. Mengembalikan dict
    ndvi, nbr (NaN bila < 1 pengamatan), n (jumlah pengamatan cerah) dan daftar citra.
    batas_hari (opsional, larik hari sejak 1970 per piksel): pengamatan hanya dipakai bila tanggal citranya sebelum
    batas itu, mis. awal bulan piksel itu terbakar, supaya komposit tetap pra-kebakaran.
    indeks: indeks yang dihitung ("ndvi", "nbr"); satu indeks saja menghemat memori.
    harmonisasi: kurangkan offset BOA (lihat offset_boa) supaya sebanding dengan dasar 2026 dari Earth Search."""
    from scipy.ndimage import binary_dilation
    s = SRC[source]
    st = None
    used = []
    for f in items:
        assets = f["assets"]
        try:
            scl = _read_to_grid(_sign(assets[s["bands"]["scl"]]["href"], source), cfg, "nearest").astype(np.int16)
            clear = np.isin(scl, list(CLEAR_SCL))
            if clear.sum() == 0:
                continue
            clear &= ~binary_dilation(np.isin(scl, list(CLOUD_SCL)), iterations=3)
            b = {k: _read_to_grid(_sign(assets[v]["href"], source), cfg, "nearest" if k == "b12" else "bilinear")
                 for k, v in s["bands"].items() if k != "scl"}
        except Exception as e:
            log(f"lewati {f['id']}: {e}")
            continue
        if harmonisasi:
            off = offset_boa(f, source)
            if off:
                b = {k: np.where(v > 0, v - off, 0.0).astype(np.float32) for k, v in b.items()}
        ok = clear & (b["b08"] > 0) & (b["b04"] > 0) & (b["b12"] > 0)
        if batas_hari is not None:
            hari = (dt.date.fromisoformat(f["properties"]["datetime"][:10]) - dt.date(1970, 1, 1)).days
            ok &= hari < batas_hari
        if not ok.any():
            continue
        if st is None:
            st = {k: np.full((slots,) + scl.shape, np.nan, np.float32) for k in indeks}
            st["n"] = np.zeros(scl.shape, np.int16)
        with np.errstate(invalid="ignore", divide="ignore"):
            val = {}
            if "ndvi" in st:
                val["ndvi"] = (b["b08"] - b["b04"]) / (b["b08"] + b["b04"])
            if "nbr" in st:
                val["nbr"] = (b["b08"] - b["b12"]) / (b["b08"] + b["b12"])
        slot = st["n"] % slots
        for name, v in val.items():
            arr = st[name]
            for k in range(slots):
                m = ok & (slot == k)
                arr[k][m] = v[m]
        st["n"][ok] += 1
        used.append(f["id"])
        log(f"pakai {f['id']} ({ok.mean() * 100:.0f}% AOI cerah)")
    if st is None:
        raise RuntimeError("Tidak ada citra cerah di jendela waktu ini.")
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        out = {k: np.nanmedian(st[k], axis=0).astype(np.float32) for k in indeks}
        out["n"] = st["n"]
    return out, used
