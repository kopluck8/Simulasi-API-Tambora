"""Tes pemodelan per musim lama: landscape awal kemarau tahun lain, titik panas arsip FIRMS, skor bentuk di area
yang diketahui, asal-api --musim, dan ringkasan lintas musim."""
import argparse
import datetime as dt
import json
import math
import os

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(__file__))


def _cfg():
    import tomllib
    return tomllib.load(open(os.path.join(ROOT, "config", "tambora.toml"), "rb"))


# ---------------------------------------------------------------- landscape tahun lain
def test_fuel_tahun_kelas_dari_ndvi_dan_tetap_bila_kurang_pengamatan():
    from tamborafire import landscape as L
    cfg = _cfg()
    b = cfg["mingguan"]["batas_ndvi"]                       # [0,317, 0,593, 0,781]
    fuel0 = np.array([[31, 31, 31, 31], [32, 32, 161, 93]], np.int16)
    ndvi = np.array([[0.10, 0.40, 0.70, 0.90], [0.50, np.nan, 0.95, 0.95]], np.float32)
    n = np.array([[5, 5, 5, 5], [1, 0, 5, 5]], np.int16)
    fuel, info = L.fuel_tahun(fuel0, ndvi, n, cfg)
    assert info["batas_ndvi"] == [round(x, 4) for x in b]
    assert fuel[0].tolist() == [30, 31, 32, 33]                 # savana dikelaskan ulang dari NDVI tahun itu
    assert fuel[1].tolist() == [32, 32, 161, 93]                # pengamatan < 2 / NaN tetap; hutan & non-bakar tetap
    assert info["piksel_savana"] == 6 and info["piksel_dari_citra"] == 4 and info["piksel_tetap_dasar"] == 2


def test_batas_prakebakaran_hanya_bulan_di_dalam_jendela(tmp_path):
    from pyproj import Transformer
    from rasterio.transform import from_origin
    from tamborafire import landscape as L
    tr = from_origin(600000, 9090000, 10, 10)
    ll = Transformer.from_crs(32750, 4326, always_xy=True).transform

    def kotak(x0, y0, x1, y1):
        k = [ll(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        return [k + [k[0]]]
    fitur = []
    for i, (th, bl) in enumerate([(2023, 5), (2023, 6), (2023, 7), (2023, 8), (2024, 7), (2023, None)]):
        x0 = 600000 + 100 * i
        fitur.append(dict(type="Feature", properties=dict(tahun=th, bulan=bl, historis=True),
                          geometry=dict(type="Polygon", coordinates=kotak(x0 + 10, 9089910, x0 + 90, 9089990))))
    p = tmp_path / "bidang.geojson"
    p.write_text(json.dumps(dict(type="FeatureCollection", features=fitur)))
    a, info = L.batas_prakebakaran(str(p), 2023, (10, 60), tr, 32750, dt.date(2023, 6, 1), dt.date(2023, 7, 31))
    hari = lambda d: (d - dt.date(1970, 1, 1)).days
    assert info["bidang"] == 2                                  # hanya Juni dan Juli 2023
    besar = np.iinfo(np.int32).max
    assert a[5, 5] == besar                                     # Mei: terbakar sebelum jendela, komposit = sesudah api
    assert a[5, 15] == hari(dt.date(2023, 6, 1)) and a[5, 25] == hari(dt.date(2023, 7, 1))
    assert a[5, 35] == besar and a[5, 45] == besar and a[5, 55] == besar   # Agustus, tahun lain, tanpa bulan
    tanpa, info0 = L.batas_prakebakaran(str(tmp_path / "tidak_ada.geojson"), 2023, (10, 60), tr, 32750,
                                        dt.date(2023, 6, 1), dt.date(2023, 7, 31))
    assert tanpa is None and info0["bidang"] == 0


def test_median_komposit_batas_hari(monkeypatch):
    """Pengamatan sesudah batas hari piksel (awal bulan terbakar) tidak dipakai; satu indeks saja bisa dihitung."""
    from tamborafire import sentinel2 as S2
    cfg = {"aoi": {"epsg": 32750, "west": 0, "north": 40, "east": 40, "south": 0, "res": 10}}
    tanggal = [dt.date(2023, 6, 5), dt.date(2023, 6, 20), dt.date(2023, 7, 10)]
    nir = {tanggal[0]: 3000.0, tanggal[1]: 3000.0, tanggal[2]: 1500.0}     # 10 Jul: gelap (sesudah terbakar)

    def baca(href, cfg_, resampling):
        d, band = href.split("|")
        d = dt.date.fromisoformat(d)
        if band == "scl":
            return np.full((4, 4), 4, np.float32)
        return np.full((4, 4), nir[d] if band == "nir" else 1000.0, np.float32)
    monkeypatch.setattr(S2, "_read_to_grid", baca)
    items = [{"id": f"S2_{d}", "properties": {"datetime": f"{d}T02:00:00Z"},
              "assets": {b: {"href": f"{d}|{b}"} for b in ("red", "nir", "swir22", "scl")}} for d in tanggal]
    batas = np.full((4, 4), np.iinfo(np.int32).max, np.int32)
    batas[0, 0] = (dt.date(2023, 7, 1) - dt.date(1970, 1, 1)).days
    out, used = S2.median_composite(cfg, items, "earthsearch", slots=4, batas_hari=batas, indeks=("ndvi",),
                                    log=lambda *a: None)
    assert set(out) == {"ndvi", "n"} and len(used) == 3
    assert out["n"][0, 0] == 2 and out["n"][1, 1] == 3
    assert out["ndvi"][0, 0] == pytest.approx(0.5)                          # hanya 5 & 20 Juni
    assert out["ndvi"][1, 1] == pytest.approx(0.5)                          # median (0,5; 0,5; 0,2)


def test_offset_boa_dan_harmonisasi(monkeypatch):
    """DN Planetary Computer baseline >= 04.00 memuat offset +1000; NDVI harmonisasi = NDVI dasar Earth Search."""
    from tamborafire import sentinel2 as S2
    pc = lambda pb, d="2023-06-10": {"properties": {"s2:processing_baseline": pb, "datetime": d + "T02:23:29Z"}}
    assert S2.offset_boa(pc("05.09")) == 1000 and S2.offset_boa(pc("05.10")) == 1000
    assert S2.offset_boa(pc("03.01", "2021-06-10")) == 0
    assert S2.offset_boa({"properties": {"datetime": "2021-06-10T02:00:00Z"}}) == 0
    assert S2.offset_boa({"properties": {"datetime": "2023-06-10T02:00:00Z"}}) == 1000
    assert S2.offset_boa({"properties": {"earthsearch:boa_offset_applied": True, "s2:processing_baseline": "05.09"}},
                         "earthsearch") == 0
    assert S2.offset_boa({"properties": {"datetime": "2023-06-10T02:00:00Z"}}, "earthsearch") == 0
    cfg = {"aoi": {"epsg": 32750, "west": 0, "north": 20, "east": 20, "south": 0, "res": 10}}

    def baca(href, cfg_, resampling):                                   # reflektan merah 0,05, NIR 0,30, + offset
        band = href.split("|")[1]
        return np.full((2, 2), {"scl": 4.0, "red": 1500.0, "nir": 4000.0, "swir22": 2500.0}[band], np.float32)
    monkeypatch.setattr(S2, "_read_to_grid", baca)
    it = [{"id": "a", "properties": {"datetime": "2023-06-10T02:00:00Z", "s2:processing_baseline": "05.09",
                                     "earthsearch:boa_offset_applied": False},
           "assets": {b: {"href": f"a|{b}"} for b in ("red", "nir", "swir22", "scl")}}]
    mentah, _ = S2.median_composite(cfg, it, "earthsearch", indeks=("ndvi",), log=lambda *a: None)
    harm, _ = S2.median_composite(cfg, it, "earthsearch", indeks=("ndvi",), log=lambda *a: None, harmonisasi=True)
    assert mentah["ndvi"][0, 0] == pytest.approx(2500 / 5500)
    assert harm["ndvi"][0, 0] == pytest.approx(0.25 / 0.35)


def test_tanpa_ganda():
    """Akuisisi yang sama dengan dua versi pemrosesan: simpan yang terbaru; petak lain tetap dipakai."""
    from tamborafire import sentinel2 as S2
    def item(i, petak, pb, gen, waktu="2023-06-03T02:23:29.024Z", plat="Sentinel-2B"):
        return {"id": i, "properties": {"platform": plat, "s2:mgrs_tile": petak, "datetime": waktu,
                                        "s2:processing_baseline": pb, "s2:generation_time": gen}}
    items = [item("lama", "50LPR", "05.09", "2023-06-03T07:26:55Z"), item("baru", "50LPR", "05.10", "2024-09-13T09:04:54Z"),
             item("lain", "50MPS", "05.09", "2023-06-03T07:26:52Z"),
             item("besok", "50LPR", "05.09", "2023-06-08T08:28:13Z", waktu="2023-06-08T02:23:31.024Z", plat="Sentinel-2A")]
    assert [f["id"] for f in S2.tanpa_ganda(items)] == ["baru", "lain", "besok"]
    assert [f["id"] for f in S2.tanpa_ganda([{"id": "x", "properties": {}}, {"id": "y", "properties": {}}])] == ["x", "y"]


def test_dasar_tahun_dari_citra(tmp_path, monkeypatch):
    import rasterio
    from rasterio.transform import from_origin
    from tamborafire import cli, sentinel2 as S2
    cfg = _cfg()
    n = 30
    tr = from_origin(600000, 9090000, 10, 10)
    dasar = tmp_path / "dasar"
    dasar.mkdir()
    nilai = dict(elev=300, slope=5, aspect=90, fuel=31, cover=0, height=0, cbh=0, cbd=0)
    for k, v in nilai.items():
        a = np.full((n, n), v, np.int16)
        if k == "fuel":
            a[:, 20:] = 161                                                 # hutan di timur
        with rasterio.open(dasar / cfg["dasar"][k], "w", driver="GTiff", width=n, height=n, count=1, dtype="int16",
                           crs="EPSG:32750", transform=tr) as d:
            d.write(a, 1)
    from pyproj import Transformer
    ll = Transformer.from_crs(32750, 4326, always_xy=True).transform
    k = [ll(x, y) for x, y in ((600000, 9090000), (600300, 9090000), (600300, 9089700), (600000, 9089700))]
    p_tn = tmp_path / "tn.geojson"
    p_tn.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [k + [k[0]]]}}]}))
    cfg["kawasan"] = dict(cfg["kawasan"], tn=str(p_tn))
    dipanggil = {}

    def cari(cfg_, end, days, src, cloud, start=None):
        dipanggil["jendela"] = (start, end)
        return [{"id": "S2A_20230610", "properties": {"datetime": "2023-06-10T02:00:00Z"}},
                {"id": "S2B_20230720", "properties": {"datetime": "2023-07-20T02:00:00Z"}}]

    def komposit(cfg_, items, src, slots=6, log=print, batas_hari=None, indeks=("ndvi", "nbr"), harmonisasi=False):
        dipanggil["slots"], dipanggil["indeks"], dipanggil["harmonisasi"] = slots, indeks, harmonisasi
        ndvi = np.full((n, n), 0.7, np.float32)                             # K3
        ndvi[:10] = 0.2                                                     # utara: K1
        jumlah = np.full((n, n), 6, np.int16)
        jumlah[25:, :] = 1                                                  # selatan: pengamatan kurang -> kelas dasar
        return dict(ndvi=ndvi, n=jumlah), [f["id"] for f in items]
    monkeypatch.setattr(S2, "search", cari)
    monkeypatch.setattr(S2, "median_composite", komposit)
    out, st = tmp_path / "dasar_2023", tmp_path / "landscape_2023.json"
    args = argparse.Namespace(tahun=2023, dasar=str(dasar), out=str(out), status=str(st), bidang=str(tmp_path / "x.geojson"),
                              dari="06-01", sampai="07-31", slot=12, drive=False, ulang=False)
    cli.cmd_dasar_tahun(args, cfg)
    assert dipanggil["jendela"] == (dt.date(2023, 6, 1), dt.date(2023, 7, 31))
    assert dipanggil["slots"] == 12 and dipanggil["indeks"] == ("ndvi",) and dipanggil["harmonisasi"] is True
    with rasterio.open(out / cfg["dasar"]["fuel"]) as d:
        f = d.read(1)
    assert (f[:10, :20] == 30).all() and (f[10:25, :20] == 32).all() and (f[25:, :20] == 31).all()
    assert (f[:, 20:] == 161).all()
    for kk in ("elev", "slope", "aspect", "cover", "height", "cbh", "cbd"):
        assert (out / cfg["dasar"][kk]).exists()
    info = json.load(open(st))
    assert info == json.load(open(out / "dasar_tahun.json"))
    assert info["tahun"] == 2023 and info["citra"] == 2 and info["citra_tanggal"] == ["2023-06-10", "2023-07-20"]
    assert info["kawasan"]["kelas_ha"] == {"30": 2.0, "31": 1.0, "32": 3.0, "33": 0.0}     # 10 m: 1 sel = 0,01 ha
    assert info["kawasan"]["dasar_ha"]["31"] == 6.0 and info["kawasan"]["pindah_ha"] == {"31>30": 2.0, "31>32": 3.0}
    assert info["tetap_dasar_ha"] == 1.0 and info["dari_citra_ha"] == 5.0


# ---------------------------------------------------------------- titik panas arsip FIRMS
def test_firms_rencana_arsip_lalu_nrt_tanpa_tumpang_tindih():
    from tamborafire import firms
    txt = ("data_id,min_date,max_date\nMODIS_NRT,2025-06-01,2026-11-27\nMODIS_SP,2000-11-01,2025-05-31\n"
           "VIIRS_SNPP_NRT,2025-04-01,2026-11-27\nVIIRS_SNPP_SP,2012-01-20,2025-03-31\n"
           "VIIRS_NOAA20_NRT,2025-04-01,2026-11-27\nVIIRS_NOAA20_SP,2018-04-01,2025-03-31\n"
           "VIIRS_NOAA21_NRT,2024-01-17,2026-11-27\nLANDSAT_NRT,2022-06-20,2026-11-27\n")
    t = firms.baca_ketersediaan(txt)
    assert t["VIIRS_SNPP_SP"] == (dt.date(2012, 1, 20), dt.date(2025, 3, 31))
    r = firms.rencana(dt.date(2025, 1, 1), dt.date(2025, 12, 31), t)
    d = {s: (a.isoformat(), b.isoformat()) for s, a, b in r}
    assert d["VIIRS_SNPP_SP"] == ("2025-01-01", "2025-03-31") and d["VIIRS_SNPP_NRT"] == ("2025-04-01", "2025-12-31")
    assert d["MODIS_SP"] == ("2025-01-01", "2025-05-31") and d["MODIS_NRT"] == ("2025-06-01", "2025-12-31")
    assert d["VIIRS_NOAA21_NRT"] == ("2025-01-01", "2025-12-31") and "LANDSAT_NRT" not in d
    r23 = {s for s, _, _ in firms.rencana(dt.date(2023, 1, 1), dt.date(2023, 12, 31), t)}
    assert r23 == {"VIIRS_SNPP_SP", "VIIRS_NOAA20_SP", "MODIS_SP"}             # 2023 seluruhnya dari arsip standar
    assert firms.rencana(dt.date(2023, 1, 1), dt.date(2023, 12, 31), {}) == []


# ---------------------------------------------------------------- skor bentuk di area yang diketahui
def test_sorensen_hanya_di_sel_yang_diketahui():
    from tamborafire.validate import sorensen_equal_area
    tiba = np.full((10, 20), np.nan)
    tiba[:, :] = np.add.outer(np.zeros(10), np.abs(np.arange(20) - 5.0))  # api dari kolom 5 ke dua arah
    obs = np.zeros((10, 20), bool)
    obs[:, 5:12] = True                                        # SHP hanya mencatat bagian di dalam kawasan (kolom >= 5)
    tahu = np.zeros((10, 20), bool)
    tahu[:, 5:] = True                                         # kolom < 5 di luar kawasan: tidak diketahui
    s_semua, _, _ = sorensen_equal_area(tiba, obs)
    s_tahu, _, mod = sorensen_equal_area(tiba, obs, tahu)
    assert s_tahu == pytest.approx(1.0) and s_semua < 0.75
    assert not mod[:, :5].any()


# ---------------------------------------------------------------- asal-api --musim (ujung ke ujung, cuaca buatan)
def _kotak_ll(g, x0, y0, x1, y1):
    xs, ys = [x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0]
    lon, lat = g.ke_ll.transform(xs, ys)
    return [[round(a, 8), round(b, 8)] for a, b in zip(lon, lat)]


def test_asal_api_musim_lama_ujung_ke_ujung(tmp_path, monkeypatch):
    import rasterio
    from rasterio.transform import from_origin
    from tamborafire import asal as A
    from tamborafire import cli
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    cfg = _cfg()
    cfg["aoi"].update(west=600000, north=9090000, east=606000, south=9084000)
    g = A.Grid(cfg, 30.0)
    n = 600
    tr = from_origin(600000, 9090000, 10, 10)
    dasar = tmp_path / "dasar"
    dasar.mkdir()
    for k, v in dict(elev=400, slope=3, aspect=90, fuel=31, cover=0, height=0, cbh=0, cbd=0).items():
        with rasterio.open(dasar / cfg["dasar"][k], "w", driver="GTiff", width=n, height=n, count=1, dtype="int16",
                           crs="EPSG:32750", transform=tr) as d:
            d.write(np.full((n, n), v, np.int16), 1)
    json.dump(dict(tahun=2023, jendela=["2023-06-01", "2023-07-31"], citra=9), open(dasar / "dasar_tahun.json", "w"))
    p_tn = tmp_path / "tn.geojson"                              # TN = separuh barat (x < 603 km)
    p_tn.write_text(json.dumps(dict(type="FeatureCollection", features=[dict(type="Feature", properties={}, geometry=dict(
        type="Polygon", coordinates=[_kotak_ll(g, 600000, 9084000, 603000, 9090000)]))])))
    cfg["kawasan"] = dict(cfg["kawasan"], tn=str(p_tn))
    bidang = [  # 2023 Agustus di dalam TN; 2024 dan musim berjalan tidak boleh ikut
        dict(type="Feature", properties=dict(id="2023-B001", tahun=2023, historis=True, bulan=8, luas_ha=144.0,
                                             tanggal="2023-08-31", asli=dict(Bulan="Agustus", Tahun="2023")),
             geometry=dict(type="Polygon", coordinates=[_kotak_ll(g, 601500, 9086500, 602970, 9087700)])),
        dict(type="Feature", properties=dict(id="2024-B001", tahun=2024, historis=True, bulan=8, luas_ha=36.0,
                                             tanggal="2024-08-31", asli=dict(Bulan="Agustus", Tahun="2024")),
             geometry=dict(type="Polygon", coordinates=[_kotak_ll(g, 600600, 9088200, 601200, 9088800)])),
        dict(type="Feature", properties=dict(id="B001", luas_ha=36.0, tanggal="2026-08-30"),
             geometry=dict(type="Polygon", coordinates=[_kotak_ll(g, 601800, 9088200, 602400, 9088800)]))]
    p_b = tmp_path / "bidang.geojson"
    p_b.write_text(json.dumps(dict(type="FeatureCollection", features=bidang)))
    # titik panas 2023: api dari luar TN (timur) merambat searah angin uji (dari 110 derajat) ke barat masuk TN;
    # SHP hanya mencatat bagian di dalam TN
    titik = [((603250, 9087000), "2023-08-12T13:20"), ((603150, 9087050), "2023-08-12T13:20"),
             ((602500, 9087150), "2023-08-13T01:40"), ((602450, 9087000), "2023-08-13T01:40"),
             ((601800, 9087250), "2023-08-13T13:10"), ((601750, 9087100), "2023-08-13T13:10")]
    lon, lat = g.ke_ll.transform([p[0] for p, _ in titik], [p[1] for p, _ in titik])
    pts = [dict(t=dt.datetime.fromisoformat(s), lat=la, lon=lo, sensor="NOAA20", conf="H", desa="", kec="", kab="",
                src="FIRMS") for (_, s), la, lo in zip(titik, lat, lon)]
    p_t = tmp_path / "titik_panas_2023.geojson"
    lin = [("NOAA20", dt.datetime(2023, 8, d, h, m)) for d in range(8, 15) for h, m in ((1, 40), (13, 15))]
    A.tulis_hotspot(pts, str(p_t), lin, dict(firms=dict(sejak="2023-01-01")))
    asli = A.CuacaUji
    monkeypatch.setattr(A, "CuacaUji", lambda mulai=None, sampai=None: asli(ws=4.0, wd=110.0, mulai=mulai, sampai=sampai))
    st, kel = tmp_path / "asal_api_2023.json", tmp_path / "asal_api_2023"
    args = argparse.Namespace(musim=2023, titik=str(p_t), firms_ulang=False, dasar=str(dasar), lcp=None,
                              delineasi="docs/data/areal_terbakar.geojson", bidang_areal=str(p_b), bekas_s2=None,
                              status=str(st), keluaran=str(kel), kerja=str(tmp_path / "kerja"), proses=1, min_ha=1.0,
                              zona_luar_tn=None, hanya=None, ulang=True, tanpa_firms=True, firms_sejak=None, cuaca_uji=True)
    cli.cmd_asal_api(args, cfg)
    s = json.load(open(st))
    d = s["data"]
    assert d["musim"] == 2023 and d["musim_berjalan"] is False and d["landscape_tahun"] == 2023
    assert "awal kemarau 2023" in d["landscape"]
    assert d["areal_terbakar"]["bidang"] == 1 and d["areal_terbakar"]["sumber"].startswith("rekap SHP tahunan 2023")
    ok = [e for e in s["kejadian"] if e.get("t_mulai")]
    assert len(ok) == 1 and ok[0]["bidang"] == ["2023-B001"] and ok[0]["deteksi_awal"].startswith("2023-08-12")
    assert ok[0]["t_mulai"] <= "2023-08-12T13:20" and ok[0]["sorensen"] > 0.3
    assert (kel / "peta.geojson").exists() and (kel / "k" / (ok[0]["id"] + ".json")).exists()
    # ringkasan lintas musim membaca file musim ini
    os.makedirs(tmp_path / "docs" / "status")
    os.replace(st, tmp_path / "docs" / "status" / "asal_api_2023.json")
    ix = A.indeks_musim(str(tmp_path), {str(k): v for k, v in cfg["kalibrasi"]["ros_adjust"].items()})
    assert [m["musim"] for m in ix["musim"]] == [2023] and ix["musim"][0]["keluaran"] == "data/asal_api_2023"
    assert ix["musim"][0]["ikut_gabungan"] and ix["musim"][0]["angka"]["kejadian"] == 1


def _status(path, musim, kal_rows, ra, kejadian=()):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    kal = dict(n=len(kal_rows), cukup=len(kal_rows) >= 3, kejadian=kal_rows, kelas={}, global_faktor=1.0)
    json.dump(dict(dibuat="2026-11-28T00:00:00+00:00", data=dict(musim=musim, ros_adjust=ra), ringkasan={},
                   kalibrasi=kal, kejadian=list(kejadian)), open(path, "w"))


def test_indeks_musim_kalibrasi_gabungan(tmp_path):
    from tamborafire import asal as A
    ra = {"31": 0.77, "32": 0.365}
    rng = np.random.default_rng(3)

    def baris(prefix, n, faktor):
        out = []
        for i in range(n):
            w = rng.dirichlet(np.ones(2))
            kom = {"31": round(float(w[0]), 4), "32": round(float(w[1]), 4)}
            k = math.exp(sum(math.log(faktor[c]) * kom[c] for c in kom))
            out.append(dict(id=f"{prefix}{i}", k=k, k_p05=k / 1.2, k_p95=k * 1.2, komposisi=kom, sorensen=0.6))
        return out
    s = tmp_path / "docs" / "status"
    _status(str(s / "asal_api.json"), 2026, baris("K26-", 8, {"31": 1.0, "32": 1.0}), ra)
    _status(str(s / "asal_api_2023.json"), 2023, baris("K23-", 8, {"31": 0.8, "32": 1.25}), ra)
    _status(str(s / "asal_api_2024.json"), 2024, baris("K24-", 6, {"31": 0.8, "32": 1.25}), {"31": 1.0})  # koreksi lain
    ix = A.indeks_musim(str(tmp_path), ra)
    per = {m["musim"]: m for m in ix["musim"]}
    assert sorted(per) == [2023, 2024, 2026] and per[2026]["berjalan"] and not per[2023]["berjalan"]
    assert per[2026]["status"] == "status/asal_api.json" and per[2023]["status"] == "status/asal_api_2023.json"
    assert per[2024]["ikut_gabungan"] is False and per[2023]["ikut_gabungan"] is True
    gab = ix["gabungan"]
    assert gab["cukup"] and gab["n"] == 16 and gab["per_musim"] == {2026: 8, 2023: 8}
    assert {e["musim"] for e in gab["kejadian"]} == {2023, 2026}
    uji = ix["uji_musim_lama"]
    assert uji["musim"] == [2023] and uji["n"] == 8
    assert uji["kelas"]["31"]["faktor"] == pytest.approx(0.8, rel=0.15)
    assert uji["kelas"]["32"]["faktor"] == pytest.approx(1.25, rel=0.15)


def test_uji_holdout_saran_gabungan():
    """Bias kelas yang sama di semua musim lolos uji hold-out; bias berlawanan antarmusim tidak lolos."""
    from tamborafire import asal as A

    def baris(musim, k, n=5):
        return [dict(id=f"K{musim}-{i}", musim=musim, tahap="bebas", galat_waktu_jam=0.0, sorensen=0.6,
                     komposisi={"31": 0.9, "lain": 0.1}, k_p50=k * (1.0 + 0.02 * i), k_p05=k * 0.8, k_p95=k * 1.25)
                for i in range(n)]
    sama = A.uji_holdout(baris(2025, 0.5) + baris(2026, 0.5), musim_berjalan=2026)
    assert sama["lolos"] is True and set(sama["per_musim"]) == {"2025", "2026"}
    assert sama["per_kejadian"]["sesudah_rerata"] < sama["per_kejadian"]["sebelum_rerata"]
    assert sama["per_musim"]["2026"]["berjalan"] is True
    lawan = A.uji_holdout(baris(2025, 0.5) + baris(2026, 2.0), musim_berjalan=2026)
    assert lawan["lolos"] is False
    assert lawan["per_musim"]["2026"]["sesudah_rerata"] > lawan["per_musim"]["2026"]["sebelum_rerata"]
