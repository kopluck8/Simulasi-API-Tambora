"""Rekap areal terbakar tahun-tahun sebelumnya (karhut_tahunan) dan pemisahan musim di pembaca bidang."""
import json
import os
import zipfile

import pytest

from tamborafire import delineasi as D
from tamborafire import karhut_tahunan as K

ROOT = os.path.dirname(os.path.dirname(__file__))
TN = os.path.join(ROOT, "docs", "data", "batas_tn.geojson")
RESORT = os.path.join(ROOT, "docs", "data", "batas_resort.geojson")
ZONASI = os.path.join(ROOT, "docs", "data", "zonasi.geojson")

# kotak di dalam Resort Doroncanga (WGS84)
A = (117.975, -8.335, 117.985, -8.325)
B = (117.980, -8.335, 117.990, -8.325)       # separuhnya tumpang dengan A


def _fc(path, kotak_attr):
    fs = []
    for (x0, y0, x1, y1), attr in kotak_attr:
        ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        fs.append({"type": "Feature", "properties": attr, "geometry": {"type": "Polygon", "coordinates": [ring]}})
    json.dump({"type": "FeatureCollection", "features": fs}, open(path, "w"))


@pytest.mark.parametrize("attr,hasil", [
    ({"Zonasi": "Zona Rimba"}, "Rimba"), ({"Zonasi": "Zri"}, "Rimba"), ({"Zonasi": "ZP"}, "Pemanfaatan"),
    ({"Zonasi": "Zona Pemamfaatan"}, "Pemanfaatan"), ({"Zonasi": "Zre"}, "Rehabilitasi"), ({"Zonasi": "ZTr"}, "Tradisional"),
    ({"Zonasi": "ZI"}, "Inti"), ({"zona": "Rehabilitasi"}, "Rehabilitasi"), ({"zona": ""}, None), ({}, None),
])
def test_zona_baku(attr, hasil):
    assert K.zona_baku(attr) == hasil


def test_bulan_bidang():
    assert K.bulan_bidang({"Bulan": "Sepember"}, 2024) == (9, "kolom Bulan/Tanggal")       # salah ketik tetap terbaca
    assert K.bulan_bidang({"Kode": "R1BA231000012"}, 2023) == (10, "kode bidang")
    assert K.bulan_bidang({"Kode": "R1BA231000012"}, 2024) == (None, None)                # kode tahun lain
    assert K.bulan_bidang({"Luas": 3.2}, 2025) == (None, None)


def test_tanggal_bidang():
    assert K.tanggal_bidang(2024, 2) == ("2024-02-29", "akhir bulan terbakar (rekap tahunan)")
    assert K.tanggal_bidang(2025, None)[0] == "2025-12-31"


def test_asli_kolom_baku():
    a = K._asli({"OBJECTID": 3, "zona": "Rimba", "Grid": 593.0, "X": 0.0, "lokasi": "Doro Faku", "SHAPE_Area": 1.0}, 2025, None, "Rimba")
    assert a == {"lokasi": "Doro Faku", "Zona": "Rimba", "Grid": "593", "Tahun": "2025"}
    a = K._asli({"Bulan": "Sepember", "Zonasi": "Zri"}, 2024, 9, "Rimba")
    assert a["Bulan"] == "September" and a["Zonasi"] == "Zri" and a["Zona"] == "Rimba"


def test_daftar_dan_sidik(tmp_path):
    (tmp_path / "2023_Karhut.zip").write_bytes(b"x")
    (tmp_path / "rekap 2024.geojson").write_text("{}")
    (tmp_path / "catatan.txt").write_text("-")
    assert [t for t, _ in K.daftar(str(tmp_path))] == [2023, 2024]
    s1 = K.sidik(str(tmp_path))
    (tmp_path / "2025_Karhut.zip").write_bytes(b"y")
    assert K.sidik(str(tmp_path)) != s1


def _tahunan(tmp_path):
    th = tmp_path / "tahunan"
    th.mkdir()
    _fc(th / "2024_tmp.geojson", [(A, {"Bulan": "Agustus", "Zonasi": "Zri"})])
    # 2025 dalam zip SHP-tanpa-SHP: geojson di dalam zip juga terbaca; bulan dari kode tidak ada
    _fc(tmp_path / "isi.geojson", [(B, {"zona": ""})])
    with zipfile.ZipFile(th / "2025_Karhut.zip", "w") as z:
        z.write(tmp_path / "isi.geojson", "2025_Karhut.geojson")
    return th


def test_tambah_rekap_dan_frekuensi(tmp_path):
    th = _tahunan(tmp_path)
    drive = tmp_path / "drive"
    drive.mkdir()
    _fc(drive / "delineasi_2026-10-30.geojson", [(A, {"Bulan": "Juli", "Zona": "Rimba"})])
    sets = D.kumpulan_lokal(str(drive))
    hasil, gj = D.olah(sets, TN, RESORT, "02-20")
    gb, baris = D.bidang(sets, TN, RESORT, "02-20", baris=True)
    musim = int(hasil["awal_musim"][:4])
    hasil, gb = K.tambah(hasil, gb, TN, RESORT, str(th), K.dari_bidang(baris, musim), musim,
                         tahunan_path=str(tmp_path / "tahunan.geojson"), frekuensi_path=str(tmp_path / "frek.geojson"),
                         zonasi_path=ZONASI)
    pt = {r["tahun"]: r for r in hasil["per_tahun"]}
    assert sorted(pt) == [2024, 2025, 2026] and pt[2026]["musim_berjalan"]
    luas_a = pt[2024]["terbakar_ha"]
    assert pt[2026]["terbakar_ha"] == pytest.approx(hasil["terbakar_ha"], abs=0.2)        # sama dengan rekap musim
    assert pt[2024]["bulan"][0]["nama"] == "Agustus" and pt[2025]["bidang_tanpa_bulan"] == 1
    assert pt[2025]["pernah_terbakar_sebelumnya_ha"] == pytest.approx(luas_a / 2, rel=0.03)  # separuh B = A
    assert pt[2026]["pernah_terbakar_sebelumnya_ha"] == pytest.approx(luas_a, rel=0.01)
    assert pt[2026]["terbakar_juga_tahun_lalu_ha"] == pytest.approx(luas_a / 2, rel=0.03)
    assert pt[2024]["zona_sumber"] == "peta zonasi" and sum(z["terbakar_ha"] for z in pt[2024]["zona"]) == pytest.approx(luas_a, abs=0.3)
    assert {r["nama"] for r in pt[2024]["resort"] if r["terbakar_ha"] > 0} == {"Resort Doroncanga"}
    b = hasil["berulang"]
    kali = {k["kali"]: k["ha"] for k in b["kelas"]}
    # A terbakar 2024 dan 2026; separuh A juga 2025 -> separuh A 3 kali, separuh A 2 kali, separuh B lain 1 kali
    assert kali[3] == pytest.approx(luas_a / 2, rel=0.03) and kali[2] == pytest.approx(luas_a / 2, rel=0.03)
    assert kali[1] == pytest.approx(luas_a / 2, rel=0.03)
    assert b["pernah_ha"] == pytest.approx(luas_a * 1.5, rel=0.02)
    assert b["tumpang"]["ha"][0][2] == pytest.approx(luas_a, rel=0.01)                     # 2024 x 2026
    assert sum(z["pernah_ha"] for z in b["zona"]) == pytest.approx(b["pernah_ha"], abs=0.5)
    # bidang historis ikut di file bidang dengan id, tanggal, dan asli baku untuk Mesin Data
    hist = [f["properties"] for f in gb["features"] if f["properties"].get("historis")]
    assert [p["id"] for p in hist] == ["2024-B001", "2025-B001"]
    assert hist[0]["tanggal"] == "2024-08-31" and hist[0]["asli"]["Bulan"] == "Agustus" and hist[0]["asli"]["Tahun"] == "2024"
    assert hist[1]["tanggal"] == "2025-12-31" and hist[1]["zona_sumber"] == "peta zonasi" and hist[1]["asli"]["Zona"]
    assert len([f for f in gb["features"] if not f["properties"].get("historis")]) == 1
    assert json.load(open(tmp_path / "frek.geojson"))["features"] and json.load(open(tmp_path / "tahunan.geojson"))["features"]
    # dijalankan lagi: bidang historis lama diganti, tidak dobel
    hasil, gb = K.tambah(hasil, gb, TN, RESORT, str(th), K.dari_bidang(baris, musim), musim,
                         tahunan_path=str(tmp_path / "tahunan.geojson"), frekuensi_path=str(tmp_path / "frek.geojson"))
    assert len([f for f in gb["features"] if f["properties"].get("historis")]) == 2


def test_file_tahun_musim_berjalan_diabaikan(tmp_path):
    th = tmp_path / "tahunan"
    th.mkdir()
    _fc(th / "2026_dobel.geojson", [(A, {})])
    hasil, gb = K.tambah({"awal_musim": "2026-02-20"}, {"type": "FeatureCollection", "features": []}, TN, RESORT, str(th),
                         None, None, tahunan_path=str(tmp_path / "t.geojson"), frekuensi_path=str(tmp_path / "f.geojson"))
    assert hasil["per_tahun"] == [] and gb["features"] == [] and "berulang" not in hasil
    assert "diabaikan" in hasil["tahunan"]["peringatan"][0]


def test_milik_musim():
    from tamborafire.atribut import milik_musim
    kini = {"id": "B001", "tanggal": "2026-10-30"}
    lama = {"id": "2024-B001", "tahun": 2024, "historis": True, "tanggal": "2024-08-31"}
    assert milik_musim(kini) and not milik_musim(lama)
    assert milik_musim(lama, 2024) and not milik_musim(kini, 2024) and milik_musim(kini, 2026)
