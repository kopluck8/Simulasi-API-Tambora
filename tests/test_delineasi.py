import datetime as dt
import json
import os
import zipfile

import pytest

from tamborafire import delineasi as D

ROOT = os.path.dirname(os.path.dirname(__file__))
TN = os.path.join(ROOT, "docs", "data", "batas_tn.geojson")
RESORT = os.path.join(ROOT, "docs", "data", "batas_resort.geojson")
CONTOH = os.path.join(ROOT, "contoh", "piong_9sep", "bekas_terbakar_9sep2026_dNBR")


@pytest.mark.parametrize("teks,hasil", [
    ("delineasi_2026-10-30", dt.date(2026, 10, 30)),
    ("20261030_piong", dt.date(2026, 10, 30)),
    ("areal terbakar 30-10-2026", dt.date(2026, 10, 30)),
    ("bekas_terbakar_9sep2026_dNBR", dt.date(2026, 9, 9)),
    ("Terbakar 5 Agustus 2026", dt.date(2026, 8, 5)),
    ("30102026", dt.date(2026, 10, 30)),
    ("piong", None),
])
def test_tanggal_dari_nama(teks, hasil):
    assert D.tanggal_dari_teks(teks) == hasil


def test_awal_musim():
    assert D.awal_musim(dt.date(2026, 10, 30), "06-01") == dt.date(2026, 6, 1)
    assert D.awal_musim(dt.date(2027, 2, 1), "06-01") == dt.date(2026, 6, 1)


def _geojson(path, kotak):
    x0, y0, x1, y1 = kotak
    ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    json.dump({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [ring]}}]}, open(path, "w"))


def test_gabung_tidak_menghitung_dua_kali(tmp_path):
    # Dua delineasi tumpang tindih di Resort Doroncanga (kotak derajat, WGS84; batas 7 resort kajian 2026)
    _geojson(tmp_path / "2026-09-01.geojson", (117.975, -8.335, 117.985, -8.325))
    _geojson(tmp_path / "2026-09-06.geojson", (117.980, -8.335, 117.990, -8.325))   # setengahnya sudah ada
    with zipfile.ZipFile(tmp_path / "Delineasi 9 Sep 2026.zip", "w") as z:            # SHP UTM dengan .prj
        for e in (".shp", ".shx", ".dbf", ".prj"):
            z.write(CONTOH + e, "piong" + e)
    hasil, gj = D.olah(D.kumpulan_lokal(str(tmp_path)), TN, RESORT)
    r = hasil["riwayat"]
    assert [x["tanggal"] for x in r] == ["2026-09-01", "2026-09-06", "2026-09-09"]
    assert r[1]["baru_ha"] == pytest.approx(r[0]["baru_ha"] / 2, rel=0.02)
    assert r[2]["baru_ha"] == pytest.approx(364.6, abs=0.5)                            # LUAS_HA di DBF contoh
    assert hasil["terbakar_ha"] == pytest.approx(sum(x["baru_ha"] for x in r), abs=0.2)
    per = {x["nama"]: x["terbakar_ha"] for x in hasil["resort"]}
    assert per["Resort Doroncanga"] == pytest.approx(r[0]["baru_ha"] * 1.5, rel=0.02)
    assert len(hasil["resort"]) == 7
    assert per["Resort Oi Katupa"] == pytest.approx(364.6, abs=0.5)    # api 9 Sep dekat desa Piong: Resort Oi Katupa (batas 2026)
    assert {f["properties"]["tanggal"] for f in gj["features"]} == {"2026-09-01", "2026-09-06", "2026-09-09"}
    lon, lat = gj["features"][0]["geometry"]["coordinates"][0][0]
    assert 117.5 < lon < 118.5 and -8.6 < lat < -8.0


def test_mode_terbaru_memakai_koreksi(tmp_path):
    _geojson(tmp_path / "2026-09-01.geojson", (118.000, -8.360, 118.010, -8.350))
    _geojson(tmp_path / "2026-09-06.geojson", (118.000, -8.360, 118.005, -8.350))   # koreksi: lebih kecil
    hasil, _ = D.olah(D.kumpulan_lokal(str(tmp_path)), TN, RESORT, mode="terbaru")
    assert hasil["terbakar_ha"] == pytest.approx(hasil["riwayat"][0]["kumulatif_ha"] / 2, rel=0.02)


def test_folder_kosong(tmp_path):
    hasil, gj = D.olah(D.kumpulan_lokal(str(tmp_path)), TN, RESORT)
    assert hasil["jumlah_delineasi"] == 0 and hasil["terbakar_ha"] == 0 and gj["features"] == []


def test_awal_musim_februari():
    assert D.awal_musim(dt.date(2026, 10, 30), "02-20") == dt.date(2026, 2, 20)
    assert D.awal_musim(dt.date(2026, 2, 19), "02-20") == dt.date(2025, 2, 20)


def test_sidik_ikut_pengaturan():
    f = [{"name": "delineasi_2026-10-30.zip", "md5Checksum": "a", "modifiedTime": "t"}]
    assert D.sidik(f) == D.sidik(f, "")
    assert D.sidik(f, "06-01|gabung|0.01") != D.sidik(f, "02-20|gabung|0.01")


def _geojson_banyak(path, kotak_list):
    fs = []
    for i, (x0, y0, x1, y1) in enumerate(kotak_list):
        ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        fs.append({"type": "Feature", "properties": {"Nama": f"bidang {i + 1}"}, "geometry": {"type": "Polygon", "coordinates": [ring]}})
    json.dump({"type": "FeatureCollection", "features": fs}, open(path, "w"))


def test_bidang_tidak_digabung(tmp_path):
    """Bidang bersebelahan tetap terpisah dengan luas sendiri; bidang yang dikirim ulang tidak dobel."""
    _geojson_banyak(tmp_path / "2026-09-01.geojson", [(118.000, -8.360, 118.010, -8.350),
                                                     (118.010, -8.360, 118.020, -8.350)])     # bersinggungan
    _geojson_banyak(tmp_path / "2026-10-30.geojson", [(118.010, -8.360, 118.020, -8.350),     # dikirim ulang
                                                     (118.020, -8.360, 118.025, -8.350)])     # bidang baru
    sets = D.kumpulan_lokal(str(tmp_path))
    gb = D.bidang(sets, TN, RESORT)
    p = [f["properties"] for f in gb["features"]]
    assert [x["id"] for x in p] == ["B001", "B002", "B003"]
    assert p[0]["luas_ha"] == pytest.approx(p[1]["luas_ha"], rel=0.01)                     # tidak digabung
    assert p[2]["luas_ha"] == pytest.approx(p[0]["luas_ha"] / 2, rel=0.02)
    assert p[1]["tanggal"] == "2026-09-01" and p[1]["file"] == "2026-10-30.geojson"         # versi terbaru, tanggal awal
    assert p[1]["fid"] == 0 and p[2]["fid"] == 1 and p[2]["lapis"] == "2026-10-30.geojson"  # FID rekaman asli
    assert p[0]["asli"] == {"Nama": "bidang 1"} and p[0]["resort"]
    hasil, gj = D.olah(sets, TN, RESORT)
    assert hasil["terbakar_ha"] == pytest.approx(sum(x["luas_ha"] for x in p), rel=0.01)   # rekap tetap tanpa dobel
    terbaru = [f["properties"] for f in D.bidang(sets, TN, RESORT, mode="terbaru")["features"]]
    assert [x["id"] for x in terbaru] == ["B001", "B002"] and {x["tanggal"] for x in terbaru} == {"2026-10-30"}
