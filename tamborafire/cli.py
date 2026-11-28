"""Perintah baris: python -m tamborafire <perintah> ...  (atau `tambora <perintah>` setelah pip install)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tomllib
import zipfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_cfg(path=None):
    path = path or os.path.join(ROOT, "config", "tambora.toml")
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    if os.environ.get("GDRIVE_FOLDER_ID"):
        cfg["drive"]["folder_id"] = os.environ["GDRIVE_FOLDER_ID"]
    return cfg


def _rel(p):
    return p if os.path.isabs(p) or os.path.exists(p) else os.path.join(ROOT, p)


def _latlon_to_xy(args, cfg):
    if getattr(args, "latlon", None):
        from pyproj import Transformer
        lat, lon = map(float, args.latlon.split(","))
        x, y = Transformer.from_crs(4326, cfg["aoi"]["epsg"], always_xy=True).transform(lon, lat)
        args.xy = f"{x},{y}"


def _center(args):
    if args.xy:
        return tuple(map(float, args.xy.split(",")))
    import shapefile
    if str(args.api).lower().endswith((".geojson", ".json")):
        from shapely.geometry import shape
        d = json.load(open(args.api))
        b = shape((d["features"][0] if "features" in d else d)["geometry"]).bounds
    else:
        b = shapefile.Reader(str(args.api)).bbox
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _ls(args, cfg):
    from .lcp import read_lcp
    _latlon_to_xy(args, cfg)
    ls = read_lcp(args.lcp)
    if args.radius_km and not args.bbox:
        x, y = _center(args)
        r = args.radius_km * 1000
        args.bbox = f"{x - r},{y - r},{x + r},{y + r}"
    if args.bbox:
        w, s, e, n = map(float, args.bbox.split(","))
        ls = ls.crop(w, s, e, n)
    if args.res and args.res > ls.res:
        ls = ls.coarsen(int(round(args.res / ls.res)))
    return ls


def _ignition(args, ls):
    from .geo import read_ignition, ignition_from_xy
    if getattr(args, "api", None):
        m = read_ignition(args.api, ls, args.buffer)
    else:
        x, y = map(float, args.xy.split(","))
        m = ignition_from_xy(x, y, ls, args.buffer)
    if not m.any():
        sys.exit("Titik api di luar landscape / Analysis Area.")
    return m


def _ign_xy(args, ls, mask):
    if getattr(args, "xy", None):
        return tuple(map(float, args.xy.split(",")))
    r, c = np.nonzero(mask)
    return ls.west + (c.mean() + 0.5) * ls.res, ls.north - (r.mean() + 0.5) * ls.res


def _write_outputs(h, ls, out, args, x0, y0, step_min=60):
    from .geo import write_tif, perimeters, write_perimeters_shp, read_polygons
    os.makedirs(out, exist_ok=True)
    arr = np.where(np.isfinite(h.arrival), h.arrival, -1).astype(np.float32)
    write_tif(os.path.join(out, "waktu_tiba_menit.tif"), arr, ls, nodata=-1)
    write_tif(os.path.join(out, "ros_m_menit.tif"), h.ros.astype(np.float32), ls)
    write_tif(os.path.join(out, "panjang_nyala_m.tif"), h.flame.astype(np.float32), ls)
    write_tif(os.path.join(out, "intensitas_kw_m.tif"), h.intensity.astype(np.float32), ls)
    write_tif(os.path.join(out, "tipe_api.tif"), h.crown.astype(np.uint8), ls)
    tmax = float(np.nanmax(h.arrival)) if np.isfinite(h.arrival).any() else 0
    times = list(np.arange(step_min, tmax + step_min, step_min))
    per = perimeters(h.arrival, ls, times)
    if per:
        write_perimeters_shp(os.path.join(out, "perimeter.shp"), per, ls.crs_wkt, h.start)
    ha = float(np.isfinite(h.arrival).sum() * ls.res ** 2 / 1e4)
    ct = h.crown[np.isfinite(h.arrival)]
    tipe = {n: round(float((ct == v).sum() * ls.res ** 2 / 1e4), 1)
            for v, n in ((1, "permukaan"), (2, "tajuk_pasif"), (3, "tajuk_aktif"))}
    summ = dict(h.info, luas_terbakar_ha=round(ha, 1), sel_m=ls.res, metode_tajuk=getattr(args, "tajuk", "finney"),
                luas_per_tipe_api_ha=tipe, titik_api=[round(x0, 1), round(y0, 1)])
    if getattr(args, "validasi", None):
        from .validate import evaluate
        summ["validasi"] = evaluate(h.arrival, read_polygons(args.validasi), ls, x0, y0)
    json.dump(summ, open(os.path.join(out, "ringkasan.json"), "w"), indent=1, default=str)
    _png(h, ls, os.path.join(out, "peta_waktu_tiba.png"), x0, y0, getattr(args, "validasi", None))
    if getattr(args, "web", False):
        _web_outputs(h, ls, out, summ)
        try:
            from .tiga_d import dari_hasil
            dari_hasil(h, ls, summ, out)
        except Exception as e:  # data 3D opsional; simulasi tetap dianggap berhasil
            print("peringatan: data 3D tidak dibuat:", e)
    print(json.dumps(summ, indent=1, default=str))
    return summ


def _web_outputs(h, ls, out, summ):
    """Untuk halaman peta: overlay PNG transparan (waktu tiba), batas lintang/bujur, dan hasil.zip."""
    import matplotlib
    from PIL import Image
    from pyproj import Transformer
    a = np.where(np.isfinite(h.arrival), h.arrival / 60.0, np.nan)
    vmax = float(np.nanmax(a)) if np.isfinite(a).any() else 1.0
    rgba = (matplotlib.colormaps["inferno_r"](np.nan_to_num(a / max(vmax, 1e-6))) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(np.isfinite(a), 200, 0)
    Image.fromarray(rgba).save(os.path.join(out, "overlay.png"))
    tf = Transformer.from_crs(ls.crs_wkt or "EPSG:32750", 4326, always_xy=True)
    xs, ys = tf.transform([ls.west, ls.east, ls.west, ls.east], [ls.south, ls.south, ls.north, ls.north])
    lon0, lat0 = tf.transform(*summ["titik_api"])
    web = dict(summ, batas=[[min(ys), min(xs)], [max(ys), max(xs)]], jam_maks=round(vmax, 2),
               titik_latlon=[round(lat0, 5), round(lon0, 5)])
    json.dump(web, open(os.path.join(out, "web.json"), "w"), default=str)
    with zipfile.ZipFile(os.path.join(out, "hasil.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(os.listdir(out)):
            if f not in ("hasil.zip", "overlay.png", "web.json"):
                z.write(os.path.join(out, f), f)


def _png(h, ls, path, x0, y0, scar=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ext = [ls.west, ls.east, ls.south, ls.north]
    fig, ax = plt.subplots(figsize=(9, 8), dpi=110)
    elev = ls.physical()["elev"]
    ax.imshow(elev, cmap="Greys", extent=ext, alpha=0.6)
    a = np.where(np.isfinite(h.arrival), h.arrival / 60.0, np.nan)
    im = ax.imshow(a, cmap="inferno_r", extent=ext, alpha=0.85)
    fig.colorbar(im, ax=ax, label="jam sejak api mulai", shrink=0.8)
    if scar:
        from .geo import read_polygons
        g = read_polygons(scar)
        for p in getattr(g, "geoms", [g]):
            ax.plot(*p.exterior.xy, color="cyan", lw=1)
    ax.plot([x0], [y0], "c*", ms=12)
    ax.set_title("Waktu tiba api")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------- perintah
def cmd_mtt(args, cfg):
    from .simulate import Simulator
    ls = _ls(args, cfg)
    ig = _ignition(args, ls)
    sim = Simulator(ls, _rel(args.fmd or cfg["kalibrasi"]["fmd"]), _rel(args.fms or cfg["kalibrasi"]["fms"]),
                    ros_adjust={int(k): float(v) for k, v in cfg["kalibrasi"].get("ros_adjust", {}).items()},
                    crown=args.tajuk != "tanpa", crown_method=args.tajuk)
    h = sim.mtt(ig, args.kecepatan, args.arah, args.menit, wind=args.angin, mesh_res=args.mesh)
    x0, y0 = _ign_xy(args, ls, ig)
    return _write_outputs(h, ls, args.out, args, x0, y0, step_min=args.interval)


def cmd_farsite(args, cfg):
    from .simulate import Simulator
    from . import weather as WX
    from pyproj import Transformer
    ls = _ls(args, cfg)
    ig = _ignition(args, ls)
    x0, y0 = _ign_xy(args, ls, ig)
    start = dt.datetime.fromisoformat(args.mulai)
    end = start + dt.timedelta(hours=args.jam)
    if args.wxs:
        wx = WX.read_wxs(args.wxs)
        os.makedirs(args.out, exist_ok=True)
        import shutil
        shutil.copy(args.wxs, os.path.join(args.out, "cuaca_" + os.path.basename(args.wxs)))
    else:
        lon, lat = Transformer.from_crs(cfg["aoi"]["epsg"], 4326, always_xy=True).transform(x0, y0)
        wx = WX.fetch(round(lat, 4), round(lon, 4), start.date(), end.date(), cfg["simulasi"]["zona"],
                      cfg["simulasi"]["model_cuaca"], conditioning_days=3)
        os.makedirs(args.out, exist_ok=True)
        WX.write_wxs(wx, os.path.join(args.out, f"cuaca_{lat:.4f}_{lon:.4f}.wxs"))
    sim = Simulator(ls, _rel(args.fmd or cfg["kalibrasi"]["fmd"]), _rel(args.fms or cfg["kalibrasi"]["fms"]),
                    ros_adjust={int(k): float(v) for k, v in cfg["kalibrasi"].get("ros_adjust", {}).items()},
                    crown=args.tajuk != "tanpa", crown_method=args.tajuk)
    ov = {}
    if args.kecepatan is not None:
        ov["ws"] = args.kecepatan
    if args.arah is not None:
        ov["wd"] = args.arah
    cond = dt.datetime.fromisoformat(args.kondisi_mulai) if args.kondisi_mulai else None
    h = sim.farsite(ig, wx, start, end, wind=args.angin, conditioning_start=cond,
                    burn_period=tuple(args.burn), fixed_moisture=args.kadar_air_tetap, mesh_res=args.mesh,
                    wind_override=ov or None)
    return _write_outputs(h, ls, args.out, args, x0, y0, step_min=args.interval)


def cmd_wxs(args, cfg):
    from . import weather as WX
    wx = WX.fetch(args.lat, args.lon, dt.date.fromisoformat(args.mulai), dt.date.fromisoformat(args.sampai or args.mulai),
                  args.zona, args.model, args.elevasi, conditioning_days=0 if args.tanpa_kondisi else 3)
    WX.write_wxs(wx, args.out)
    print(f"{len(wx.records)} jam ditulis ke {args.out} (elevasi {wx.elevation:.0f} m)")


def cmd_landscape_dasar(args, cfg):
    from .landscape import load_base, to_landscape
    from .lcp import write_lcp
    lay, tr, crs = load_base(args.dasar, cfg)
    ls = to_landscape(lay, tr, crs.to_wkt(), cfg, "Tambora dasar")
    write_lcp(ls, args.out)
    print("ditulis", args.out, ls.shape)


def _waktu_citra(c):
    """Waktu akuisisi dari id Sentinel-2 L2A (S2C_MSIL2A_20261020T020711_...) atau ISO; UTC naif."""
    import re
    m = re.search(r"_(\d{8}T\d{6})_", c)
    if m:
        return dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    return dt.datetime.fromisoformat(c.replace("Z", "+00:00")).replace(tzinfo=None)


def cmd_update(args, cfg):
    """Update landscape: unduh dasar dari Drive, Sentinel-2 jendela tetap 21 hari sejak awal musim,
    tandai bekas terbakar, unggah. Dijalankan tiap ada citra baru; jendela yang belum lengkap dihitung ulang."""
    import rasterio
    from . import landscape as L
    from . import sentinel2 as S2
    from .lcp import write_lcp
    work = args.kerja
    os.makedirs(work, exist_ok=True)
    dasar = args.lokal_dasar or os.path.join(work, "dasar")
    drive = None
    p_state = os.path.join(work, "status_jendela_lama.tif")
    p_ref = os.path.join(work, "nbr_acuan_lama.tif")
    for p in (p_state, p_ref):
        if os.path.exists(p):
            os.remove(p)
    if not args.tanpa_drive:
        from .drive import Drive
        drive = Drive()
        root = cfg["drive"]["folder_id"].strip()
        if not root:
            sys.exit("Isi drive.folder_id di config/tambora.toml atau secret GDRIVE_FOLDER_ID.")
        try:
            inf = drive.info(root)
        except RuntimeError as e:
            sys.exit(f"Folder induk Drive tidak bisa dibuka (cek GDRIVE_FOLDER_ID): {e}")
        print(f"Folder Drive: {inf['name']}  (boleh menulis: {inf.get('capabilities', {}).get('canAddChildren')})")
        isi = [f["name"] for f in drive.ls(root)]
        print("Isi folder induk:", ", ".join(isi) or "(kosong)")
        if cfg["dasar"]["elev"] in isi:
            fid_dasar = root  # GeoTIFF dasar langsung di folder induk
        else:
            fid_dasar = drive.path(cfg["drive"]["dasar"], root)
        if not args.lokal_dasar:
            need = [cfg["dasar"][k] for k in L.LAYER_KEYS] + [cfg["dasar"]["nbr"]]
            drive.sync_down(fid_dasar, dasar, need)
            if not os.path.exists(os.path.join(dasar, cfg["dasar"]["nbr"])):
                drive.sync_down(fid_dasar, dasar, [cfg["dasar"]["s2_median"]])
        fid_ls = drive.path(cfg["drive"]["landscape"], root)
        fid_now = drive.path("terbaru", fid_ls)
        if not args.mulai_ulang:
            for name, p in (("status_jendela.tif", p_state), ("nbr_acuan.tif", p_ref)):
                f = drive.find(name, fid_now)
                if f:
                    drive.download(f["id"], p)
    elif not args.mulai_ulang:  # tanpa Drive: lanjutkan dari hasil run sebelumnya di folder kerja
        import shutil
        for name, p in (("status_jendela.tif", p_state), ("nbr_acuan.tif", p_ref)):
            if os.path.exists(os.path.join(work, "hasil", name)):
                shutil.copy(os.path.join(work, "hasil", name), p)
    lay, tr, crs = L.load_base(dasar, cfg)
    nbr0, nbr_path, made = L.base_nbr(dasar, cfg)
    if made and drive:
        drive.upload(nbr_path, fid_dasar)
    tgl = dt.date.fromisoformat(args.tanggal) if args.tanggal else dt.date.today()
    k = cfg["mingguan"]
    hari = int(k["hari"])
    mm, dd = map(int, k["awal_musim"].split("-"))
    season = dt.date(tgl.year if (tgl.month, tgl.day) >= (mm, dd) else tgl.year - 1, mm, dd)
    lama = {}
    if args.status and os.path.exists(args.status):
        try:
            lama = json.load(open(args.status))
        except ValueError:
            lama = {}
    if lama.get("awal_musim") != season.isoformat():
        lama = {}
    # status di batas jendela lengkap terakhir (bekas terbakar + NBR acuan bergulir)
    scar_prev, nbr_ref, last = None, nbr0.copy(), None
    if os.path.exists(p_state) and os.path.exists(p_ref):
        with rasterio.open(p_state) as d:
            tags = d.tags()
            t_state = dt.date.fromisoformat(tags["tanggal"]) if tags.get("tanggal") else None
            if (tags.get("awal_musim") == season.isoformat() and tags.get("metode") == L.METODE
                    and tags.get("skema") == L.SKEMA and t_state and t_state <= tgl and L.selaras(season, t_state, hari)):
                scar_prev = d.read(1)
                last = t_state
                with rasterio.open(p_ref) as r:
                    a = r.read(1).astype(np.float32)
                    nbr_ref = np.where(a == -32768, np.nan, a / 10000.0).astype(np.float32)
            else:
                print("Status lama diabaikan (metode/musim/skema berbeda); hitung ulang sejak", season)
    wins = L.jendela_musim(season, tgl, hari, last)
    if last is None:
        print(f"Hitung ulang sejak awal musim {season}: {len(wins)} jendela")
    else:
        print(f"Lanjut dari status {last}: {len(wins)} jendela ({sum(w[2] for w in wins)} lengkap)")
    ref_mask = None
    p_val = _rel(k.get("validasi_bekas", ""))
    if k.get("validasi_bekas") and os.path.exists(p_val):
        from .geo import read_polygons
        from rasterio.features import rasterize as _rz
        ref_mask = _rz([(read_polygons(p_val), 1)], out_shape=lay["fuel"].shape, transform=tr).astype(bool)
    from . import firms
    hot_pts = None
    if firms.key() and wins:
        try:
            hot_pts = firms.fetch(cfg, wins[0][0] - dt.timedelta(days=hari), wins[-1][1])
            print(f"Hotspot FIRMS: {len(hot_pts)} titik di sekitar AOI")
            if args.simpan_komposit:
                os.makedirs(args.simpan_komposit, exist_ok=True)
                json.dump(hot_pts, open(os.path.join(args.simpan_komposit, "hotspot_firms.json"), "w"))
        except Exception as e:  # tanpa hotspot tetap jalan dengan konfirmasi jendela berikutnya
            print("Hotspot FIRMS gagal diambil, pakai konfirmasi jendela berikutnya:", e)
    else:
        print("FIRMS_MAP_KEY kosong: bekas terbakar baru dihitung setelah jendela berikutnya masih gelap")
    st = dict(scar=scar_prev, fuel=L.terapkan_bekas(lay["fuel"], scar_prev, cfg), ref=nbr_ref, info={})
    used_all, per, terakhir = [], [], []

    def proses(w0, w1):
        items = S2.search(cfg, w1, 0, k["stac"], k["awan_maks"], start=w0)
        print(f"== {w0} s.d. {w1}: {len(items)} citra")
        terakhir.extend(f["properties"]["datetime"] for f in items)
        if not items:
            return
        try:
            comp, used = S2.median_composite(cfg, items, k["stac"])
        except RuntimeError as e:
            print(" ", e)
            return
        if args.simpan_komposit:
            os.makedirs(args.simpan_komposit, exist_ok=True)
            q = lambda a: np.where(np.isfinite(a[::3, ::3]), np.round(a[::3, ::3] * 10000), -32768).astype(np.int16)
            np.savez_compressed(os.path.join(args.simpan_komposit, f"komposit_{w0}_{w1}.npz"), nbr=q(comp["nbr"]),
                                ndvi=q(comp["ndvi"]), n=comp["n"][::3, ::3].astype(np.uint8))
        hot = None
        if hot_pts is not None:
            a0 = (w0 - dt.timedelta(days=hari)).isoformat()
            pts = [p for p in hot_pts if a0 <= p["tanggal"] <= w1.isoformat()]
            hot = firms.mask(pts, lay["fuel"].shape, tr, cfg["aoi"]["epsg"], float(k.get("hotspot_buffer_m", 750)))
            print(f"   hotspot {a0} s.d. {w1}: {len(pts)} titik")
        fuel, scar, ndvi, dnbr, ref, info = L.update(lay, st["ref"], comp, cfg, st["scar"], hotspot=hot)
        st.update(fuel=fuel, scar=scar, ref=ref, info=info)
        used_all.extend(used)
        per.append(dict(jendela=f"{w0}/{w1}", citra=len(used), baru_ha=info["bekas_terbakar_baru_ha"],
                        koreksi=info["koreksi_musiman_dnbr"]))
        msg = f"   bekas terbakar baru {info['bekas_terbakar_baru_ha']} ha, koreksi musiman {info['koreksi_musiman_dnbr']}"
        msg += (f"; kandidat baru {info['kandidat_baru_ha']} ha, gugur {info['kandidat_gugur_ha']} ha, "
                f"menunggu {info['kandidat_menunggu_ha']} ha; per kelompok {info['baru_per_kelompok_ha']}; "
                f"elevasi p10/50/90 {info.get('baru_elevasi_persentil_m')}")
        per[-1].update(kandidat_baru_ha=info["kandidat_baru_ha"], kandidat_gugur_ha=info["kandidat_gugur_ha"])
        if "tanpa_hotspot_diabaikan_ha" in info:
            msg += f"; petak gelap tanpa hotspot diabaikan {info['tanpa_hotspot_diabaikan_ha']} ha"
            per[-1]["tanpa_hotspot_diabaikan_ha"] = info["tanpa_hotspot_diabaikan_ha"]
        if ref_mask is not None and ref_mask.any():
            hit = (scar == 1) & ref_mask
            cand = (scar == 2) & ref_mask
            v = dnbr[ref_mask & np.isfinite(dnbr)]
            q = [round(float(x), 3) for x in np.percentile(v, [10, 50, 90])] if v.size else None
            o = dnbr[~ref_mask & np.isfinite(dnbr)]
            qo = [round(float(x), 3) for x in np.percentile(o, [50, 99, 99.9])] if o.size else None
            msg += (f"; bekas 9 Sep: terkonfirmasi {100 * hit.sum() / ref_mask.sum():.0f}%, kandidat "
                    f"{100 * cand.sum() / ref_mask.sum():.0f}%, dNBR terkoreksi di dalam p10/50/90 {q}, "
                    f"di luar p50/99/99.9 {qo}")
            per[-1]["validasi_9sep_persen"] = round(100 * float(hit.sum() / ref_mask.sum()), 1)
        print(msg)

    simpan = (scar_prev, nbr_ref.copy(), last or season)  # status untuk update berikutnya
    for w0, w1, lengkap in wins:
        proses(w0, w1)
        if lengkap:
            simpan = (None if st["scar"] is None else st["scar"].copy(), st["ref"].copy(), w1)
    scar, fuel = st["scar"], st["fuel"]
    if scar is None and last is None:
        sys.exit("Tidak ada citra cerah sama sekali; landscape tidak diperbarui.")
    if scar is None:
        scar = np.zeros(lay["fuel"].shape, np.uint8)
    fuel0 = lay["fuel"].astype(np.int16)
    lay["fuel"] = fuel
    out = os.path.join(work, "hasil")
    os.makedirs(out, exist_ok=True)
    stamp = tgl.isoformat()
    ls = L.to_landscape(lay, tr, crs.to_wkt(), cfg, f"Tambora {stamp}")
    name = f"tambora_{stamp.replace('-', '')}_10m"
    write_lcp(ls, os.path.join(out, name + ".lcp"))
    prof = dict(driver="GTiff", width=fuel.shape[1], height=fuel.shape[0], count=1, crs=crs, transform=tr,
                compress="deflate")
    with rasterio.open(os.path.join(out, "fuel_model.tif"), "w", dtype="int16", **prof) as d:
        d.write(fuel, 1)
    with rasterio.open(os.path.join(out, "bekas_terbakar_musim.tif"), "w", dtype="uint8", **prof) as d:
        d.write(scar, 1)
        d.update_tags(awal_musim=season.isoformat(), tanggal=stamp, metode=L.METODE)
    s_scar, s_ref, s_tgl = simpan
    with rasterio.open(os.path.join(out, "status_jendela.tif"), "w", dtype="uint8", **prof) as d:
        d.write(np.zeros(fuel.shape, np.uint8) if s_scar is None else s_scar.astype(np.uint8), 1)
        d.update_tags(awal_musim=season.isoformat(), tanggal=s_tgl.isoformat(), metode=L.METODE, skema=L.SKEMA)
    with rasterio.open(os.path.join(out, "nbr_acuan.tif"), "w", dtype="int16", nodata=-32768, **prof) as d:
        d.write(np.where(np.isfinite(s_ref), np.round(s_ref * 10000), -32768).astype(np.int16), 1)
    ha = float(cfg["aoi"]["res"]) ** 2 / 1e4
    info = dict(st["info"])
    info.setdefault("mode", k["mode_kelas"])
    info.setdefault("metode", L.METODE)
    for kunci in ("hotspot", "piksel_cerah_persen", "koreksi_musiman_dnbr"):
        if kunci not in info and kunci in lama:
            info[kunci] = lama[kunci]
    musim = round(float((scar == 1).sum() * ha), 1)
    info["bekas_terbakar_musim_ha"] = musim
    if "bekas_terbakar_musim_ha" in lama:
        info["bekas_terbakar_baru_ha"] = round(max(0.0, musim - float(lama["bekas_terbakar_musim_ha"])), 1)
        info["baru_sejak"] = lama.get("tanggal")
    info["luas_fuel_ha"] = {str(int(v)): round(float(c * ha), 1) for v, c in zip(*np.unique(fuel, return_counts=True))}
    # riwayat jendela: gabung dengan status lama, jendela yang sama (tanggal awal sama) diganti
    jend = {j["jendela"].split("/")[0]: j for j in lama.get("jendela", [])}
    jend.update({j["jendela"].split("/")[0]: j for j in per})
    t_akhir = [_waktu_citra(t) for t in terakhir]
    if lama.get("citra_terakhir"):
        t_akhir.append(_waktu_citra(lama["citra_terakhir"]))
    info.update(tanggal=stamp, citra=used_all, awal_musim=season.isoformat(), lcp=name + ".lcp",
                jendela=[jend[s] for s in sorted(jend)], skema=L.SKEMA, status_jendela=s_tgl.isoformat(),
                jadwal="tiap ada citra Sentinel-2 baru (dicek 2x sehari)")
    if t_akhir:
        info["citra_terakhir"] = max(t_akhir).isoformat() + "Z"
    p_res = _rel(cfg.get("kawasan", {}).get("resort", ""))
    if cfg.get("kawasan", {}).get("resort") and os.path.exists(p_res):
        info["kawasan"] = L.statistik_kawasan(p_res, fuel0, fuel, scar, tr, cfg["aoi"]["epsg"], float(cfg["aoi"]["res"]))
        print("Sisa K1-K4 di kawasan (ha):", info["kawasan"]["total"]["sisa"])
    json.dump(info, open(os.path.join(out, "ringkasan.json"), "w"), indent=1)
    L.preview_png(fuel, os.path.join(out, "pratinjau_fuel.png"), f"Fuel model Tambora {stamp}")
    zp = os.path.join(out, name + ".zip")
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (name + ".lcp", name + ".prj"):
            z.write(os.path.join(out, f), f)
        z.write(_rel(cfg["kalibrasi"]["fmd"]), os.path.basename(cfg["kalibrasi"]["fmd"]))
        z.write(_rel(cfg["kalibrasi"]["fms"]), os.path.basename(cfg["kalibrasi"]["fms"]))
    print(json.dumps({k2: v for k2, v in info.items() if k2 not in ("citra", "jendela", "kawasan")}, indent=1))
    if drive and not args.tanpa_unggah:
        arsip = drive.path(f"arsip/{stamp}", fid_ls)
        for f in ("fuel_model.tif", "bekas_terbakar_musim.tif", "ringkasan.json", "pratinjau_fuel.png"):
            drive.upload(os.path.join(out, f), arsip)
        for f in ("fuel_model.tif", "bekas_terbakar_musim.tif", "status_jendela.tif", "nbr_acuan.tif",
                  "ringkasan.json", "pratinjau_fuel.png"):
            drive.upload(os.path.join(out, f), fid_now)
        drive.upload(zp, fid_now, "landscape_terbaru_10m.zip")
        drive.upload(os.path.join(out, name + ".lcp"), fid_now, "landscape_terbaru_10m.lcp")
        drive.upload(os.path.join(out, name + ".prj"), fid_now, "landscape_terbaru_10m.prj")
        print("diunggah ke Google Drive:", cfg["drive"]["landscape"] + "/terbaru")
    if args.status and not args.tanpa_unggah:
        os.makedirs(os.path.dirname(args.status), exist_ok=True)
        json.dump(info, open(args.status, "w"), indent=1)


def cmd_cek_citra(args, cfg):
    """Ada citra Sentinel-2 baru (awan < awan_maks) sejak citra terakhir di status? Tulis baru=true/false
    ke $GITHUB_OUTPUT supaya workflow hanya memperbarui landscape bila ada citra baru."""
    from . import sentinel2 as S2
    k = cfg["mingguan"]
    st = json.load(open(args.status)) if args.status and os.path.exists(args.status) else {}
    if st.get("citra_terakhir"):
        last = _waktu_citra(st["citra_terakhir"])
    elif st.get("citra"):
        last = max(_waktu_citra(c) for c in st["citra"])
    else:
        last = None
    baru, ket = True, "belum ada status landscape"
    if last is not None:
        try:
            items = S2.search(cfg, dt.date.today(), 0, k["stac"], k["awan_maks"], start=last.date())
            new = [f for f in items if _waktu_citra(f["properties"]["datetime"]) > last + dt.timedelta(minutes=30)]
            baru = bool(new)
        except Exception as e:  # coba lagi pada jadwal cek berikutnya
            print("Katalog Sentinel-2 tidak bisa dicek:", e)
            new, baru = [], False
        tgl = sorted({f["properties"]["datetime"][:10] for f in new})
        ket = f"citra terakhir {last:%Y-%m-%d %H:%M} UTC; baru: {', '.join(tgl) or 'tidak ada'}"
    print(("ADA citra baru: " if baru else "Tidak ada citra baru: ") + ket)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"baru={'true' if baru else 'false'}\n")


def cmd_ambil_landscape(args, cfg):
    """Unduh landscape terbaru dari Drive (untuk simulasi di Actions atau di PC).
    --tahun <tahun> (musim lama): landscape awal kemarau tahun itu dari Drive dasar/tahunan/<tahun> (dibuat workflow
    Asal api musim lama), dengan bidang rekap SHP yang terbakar pada bulan sebelum --sebelum dijadikan fuel 99.
    Bila belum ada, landscape terbaru yang dipakai. Hasil selalu di <out>/landscape_terbaru_10m.lcp."""
    from .drive import Drive
    d = Drive()
    root = cfg["drive"]["folder_id"]
    os.makedirs(args.out, exist_ok=True)
    tujuan = os.path.join(args.out, "landscape_terbaru_10m.lcp")
    if getattr(args, "tahun", None):
        th = int(args.tahun)
        f = d.find(f"landscape_awal_kemarau_{th}_10m.zip", d.path(f"{cfg['drive']['dasar']}/tahunan/{th}", root))
        if f:
            import shutil
            from . import landscape as L
            from .lcp import read_lcp, write_lcp
            pz = os.path.join(args.out, f["name"])
            d.download(f["id"], pz)
            with zipfile.ZipFile(pz) as z:
                for n in z.namelist():
                    if n.lower().endswith((".lcp", ".prj")):
                        with z.open(n) as src, open(tujuan[:-4] + n[-4:].lower(), "wb") as dst:
                            shutil.copyfileobj(src, dst)
            os.remove(pz)
            info = dict(landscape=f"awal kemarau {th} (Sentinel-2 Juni-Juli)", file=f["name"])
            if args.sebelum:
                ls = read_lcp(tujuan)
                b = L.bakar_bidang_sebelum(ls.layers["fuel"], ls.transform, int(cfg["aoi"]["epsg"]), _rel(args.bidang),
                                           th, dt.date.fromisoformat(args.sebelum[:10]), int(cfg["mingguan"]["kode_terbakar"]))
                if b["bidang"]:
                    write_lcp(ls, tujuan)
                info["terbakar_sebelumnya"] = b
                print(f"bidang {th} terbakar sebelum bulan {args.sebelum[:7]}: {b['bidang']} bidang, {b['luas_ha']} ha -> fuel 99")
            _tulis_json(os.path.join(args.out, "landscape_info.json"), info)
            print(tujuan)
            return
        print(f"Landscape awal kemarau {th} belum ada di Drive; pakai landscape terbaru")
    fid = d.path(cfg["drive"]["landscape"] + "/terbaru", root)
    d.sync_down(fid, args.out, ["landscape_terbaru_10m.lcp", "landscape_terbaru_10m.prj", "ringkasan.json"])
    _tulis_json(os.path.join(args.out, "landscape_info.json"), dict(landscape="terbaru (Drive landscape/terbaru)"))
    print(tujuan)


def cmd_ambil_dasar(args, cfg):
    """Unduh GeoTIFF dasar (landscape awal musim) dan, bila diminta, bekas terbakar Sentinel-2 terbaru dari Drive."""
    from . import landscape as L
    from .drive import Drive
    d = Drive()
    root = cfg["drive"]["folder_id"].strip()
    if not root:
        sys.exit("Isi drive.folder_id di config/tambora.toml atau secret GDRIVE_FOLDER_ID.")
    isi = [f["name"] for f in d.ls(root)]
    fid = root if cfg["dasar"]["elev"] in isi else d.path(cfg["drive"]["dasar"], root)
    need = [cfg["dasar"][k] for k in L.LAYER_KEYS]
    d.sync_down(fid, args.out, need)
    kurang = [n for n in need if not os.path.exists(os.path.join(args.out, n))]
    if kurang:
        sys.exit("GeoTIFF dasar tidak lengkap di Drive: " + ", ".join(kurang))
    if args.bekas:
        f = d.find("bekas_terbakar_musim.tif", d.path(cfg["drive"]["landscape"] + "/terbaru", root))
        if f:
            os.makedirs(os.path.dirname(args.bekas) or ".", exist_ok=True)
            d.download(f["id"], args.bekas)
            print("bekas terbakar Sentinel-2:", args.bekas)
        else:
            print("bekas_terbakar_musim.tif belum ada di Drive landscape/terbaru")
    print("dasar:", args.out)


def cmd_unggah(args, cfg):
    from .drive import Drive
    d = Drive()
    fid = d.path(args.ke, cfg["drive"]["folder_id"])
    for f in args.file:
        if os.path.isdir(f):
            for g in sorted(os.listdir(f)):
                p = os.path.join(f, g)
                if os.path.isfile(p):
                    print("unggah", g); d.upload(p, fid)
        else:
            print("unggah", f); d.upload(f, fid)


def _maska_geojson(path, shape, transform, epsg):
    """Raster bool poligon GeoJSON WGS84 (mis. batas TN) di grid UTM."""
    import shapely
    from pyproj import Transformer
    from rasterio.features import rasterize
    from shapely.geometry import shape as _shape
    to = Transformer.from_crs(4326, epsg, always_xy=True).transform
    gs = [shapely.transform(_shape(f["geometry"]), lambda c: np.column_stack(to(c[:, 0], c[:, 1])))
          for f in json.load(open(path, encoding="utf-8"))["features"] if f.get("geometry")]
    if not gs:
        return np.zeros(shape, bool)
    return rasterize([(g, 1) for g in gs], out_shape=shape, transform=transform, fill=0, dtype="uint8").astype(bool)


def cmd_dasar_tahun(args, cfg):
    """Landscape awal kemarau tahun lain, untuk pemodelan terbalik dan maju per musim: kelas savana K1-K4 dari median
    NDVI Sentinel-2 Juni-Juli tahun itu dengan batas kelas tetap ([mingguan] batas_ndvi); topografi, kanopi, dan
    hutan/semak/non-bakar dari GeoTIFF dasar 2026. Piksel savana yang terbakar di dalam jendela citra (bulan dari rekap
    SHP) hanya memakai citra sebelum bulan terbakarnya. Hasil: folder GeoTIFF dasar lengkap (--out) dan ringkasan
    (--status). Dengan --drive, hasil yang sudah ada di Drive dipakai lagi dan hasil baru diunggah."""
    import shutil
    import rasterio
    from . import landscape as L
    th = int(args.tahun)
    k = cfg["mingguan"]
    names = cfg["dasar"]
    args.out = args.out or f"kerja/dasar_{th}"
    args.status = args.status if args.status is not None else f"docs/status/landscape_{th}.json"
    os.makedirs(args.out, exist_ok=True)
    for key in L.LAYER_KEYS:
        if key == "fuel":
            continue
        src, dst = os.path.join(args.dasar, names[key]), os.path.join(args.out, names[key])
        if not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src)):
            shutil.copy2(src, dst)
    with rasterio.open(os.path.join(args.dasar, names["fuel"])) as d:
        fuel0 = d.read(1).astype(np.int16)
        prof, tr, crs = d.profile, d.transform, d.crs
    p_fuel = os.path.join(args.out, names["fuel"])
    p_ndvi = os.path.join(args.out, f"ndvi_junijuli_{th}_x10000.tif")
    p_info = os.path.join(args.out, "dasar_tahun.json")
    nama_drive = dict(fuel=f"fuel_model_{th}.tif", info=f"dasar_tahun_{th}.json", ndvi=os.path.basename(p_ndvi),
                      lcp=f"landscape_awal_kemarau_{th}_10m.zip")
    d_drive = fid = None
    if args.drive:
        from .drive import Drive
        try:
            d_drive = Drive()
            fid = d_drive.path(f"{cfg['drive']['dasar']}/tahunan/{th}", cfg["drive"]["folder_id"])
        except Exception as e:  # tanpa Drive tetap jalan
            print("Drive tidak bisa dipakai:", e)
            d_drive = None
    if d_drive and not args.ulang:
        fa, fb = d_drive.find(nama_drive["fuel"], fid), d_drive.find(nama_drive["info"], fid)
        if fa and fb:
            d_drive.download(fa["id"], p_fuel)
            d_drive.download(fb["id"], p_info)
            info = json.load(open(p_info, encoding="utf-8"))
            if info.get("metode") == METODE_DASAR_TAHUN and info.get("batas_ndvi") == [round(float(x), 4) for x in k["batas_ndvi"]]:
                print(f"Landscape {th} dari Drive ({nama_drive['fuel']}, dibuat {info.get('dibuat')})")
                _tulis_json(args.status, info)
                return
            print("Landscape di Drive dibuat dengan metode/batas lain; hitung ulang.")
    from . import sentinel2 as S2
    mulai = dt.date(th, *map(int, args.dari.split("-")))
    sampai = dt.date(th, *map(int, args.sampai.split("-")))
    items = S2.search(cfg, sampai, 0, k["stac"], k.get("awan_maks", 70), start=mulai)
    n_cari = len(items)
    items = S2.tanpa_ganda(items)
    print(f"Sentinel-2 {mulai} s.d. {sampai}: {len(items)} citra (awan < {k.get('awan_maks', 70)}%)"
          + (f"; {n_cari - len(items)} versi pemrosesan ganda dibuang" if n_cari > len(items) else ""))
    if not items:
        sys.exit(f"Tidak ada citra Sentinel-2 {mulai} s.d. {sampai}.")
    batas, info_pra = L.batas_prakebakaran(_rel(args.bidang), th, fuel0.shape, tr, int(cfg["aoi"]["epsg"]), mulai, sampai)
    if info_pra["bidang"]:
        print(f"{info_pra['bidang']} bidang terbakar di dalam jendela citra ({info_pra['luas_ha']} ha): hanya citra "
              "sebelum bulan terbakarnya yang dipakai")
    comp, used = S2.median_composite(cfg, items, k["stac"], slots=args.slot, batas_hari=batas, indeks=("ndvi",),
                                     harmonisasi=True)
    n_off = sum(1 for f in items if f["id"] in set(used) and S2.offset_boa(f, k["stac"]) > 0)
    print(f"Offset BOA +1000 dikurangkan pada {n_off} dari {len(used)} citra (baseline >= 04.00)")
    fuel, info = L.fuel_tahun(fuel0, comp["ndvi"], comp["n"], cfg)
    pr = dict(prof)
    pr.update(dtype="int16", count=1, compress="deflate")
    with rasterio.open(p_fuel, "w", **pr) as o:
        o.write(fuel, 1)
    pr.update(nodata=-32768)
    with rasterio.open(p_ndvi, "w", **pr) as o:
        o.write(np.where(np.isfinite(comp["ndvi"]), np.round(comp["ndvi"] * 10000), -32768).astype(np.int16), 1)
    tn = _maska_geojson(_rel(cfg["kawasan"].get("tn", "docs/data/batas_tn.geojson")), fuel0.shape, tr, int(cfg["aoi"]["epsg"]))
    res = abs(tr.a)
    ha = res * res / 1e4
    ring = L.ringkas_fuel_tahun(fuel0, fuel, tn, res, comp["n"], info["pengamatan_min"])
    tgl = sorted(f["properties"]["datetime"][:10] for f in items if f["id"] in set(used))
    out = dict(tahun=th, metode=METODE_DASAR_TAHUN, dibuat=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
               jendela=[mulai.isoformat(), sampai.isoformat()], stac=k["stac"], awan_maks=k.get("awan_maks", 70),
               citra=len(used), citra_ganda_dibuang=n_cari - len(items), citra_tanggal=[tgl[0], tgl[-1]] if tgl else None,
               harmonisasi=dict(offset_dikurangkan=n_off, catatan="DN L2A baseline >= 04.00 dikurangi 1000 (offset BOA) "
                                "supaya sebanding dengan NDVI dasar 2026 dari Earth Search v1"),
               batas_ndvi=info["batas_ndvi"],
               pengamatan_min=info["pengamatan_min"], savana_ha=round(info["piksel_savana"] * ha, 1),
               dari_citra_ha=round(info["piksel_dari_citra"] * ha, 1), tetap_dasar_ha=round(info["piksel_tetap_dasar"] * ha, 1),
               prakebakaran=info_pra, kawasan=ring,
               keterangan=("Kelas savana K1-K4 (fuel 30-33) dari median NDVI Sentinel-2 L2A " + f"{mulai:%d %b}-{sampai:%d %b %Y}" +
                           " (offset BOA dikurangkan, sama dengan dasar 2026) dengan batas kelas tetap tahun survei; "
                           "piksel dengan pengamatan cerah kurang dari minimum, dan "
                           "piksel yang terbakar sebelum citra pertama jendela, tetap memakai kelas peta dasar 2026. "
                           "Topografi, kanopi, hutan, semak, dan non-bakar dari peta dasar 2026."))
    _tulis_json(p_info, out)
    _tulis_json(args.status, out)
    print(f"Landscape {th}: {out['dari_citra_ha']} ha savana dari citra, {out['tetap_dasar_ha']} ha tetap kelas dasar; "
          f"K1-K4 di TN {ring['kelas_ha']} (dasar 2026 {ring['dasar_ha']})")
    if d_drive:
        from .lcp import write_lcp
        lay, tr2, crs2 = L.load_base(args.out, cfg)
        lcp = os.path.join(args.out, f"landscape_awal_kemarau_{th}_10m.lcp")
        write_lcp(L.to_landscape(lay, tr2, crs2.to_wkt(), cfg, f"Tambora awal kemarau {th}"), lcp)
        pz = os.path.join(args.out, nama_drive["lcp"])
        with zipfile.ZipFile(pz, "w", zipfile.ZIP_DEFLATED) as z:
            for f in (lcp, lcp[:-4] + ".prj"):
                if os.path.exists(f):
                    z.write(f, os.path.basename(f))
                    os.remove(f)
        for src, nama in ((p_fuel, nama_drive["fuel"]), (p_ndvi, nama_drive["ndvi"]), (pz, nama_drive["lcp"]),
                          (p_info, nama_drive["info"])):
            try:
                print("unggah", nama)
                d_drive.upload(src, fid, nama)
            except Exception as e:  # unggah gagal tidak menggagalkan pemodelan
                print("   gagal:", e)


# v2: offset BOA +1000 (Planetary Computer, baseline >= 04.00) dikurangkan dan citra ganda dibuang, supaya NDVI sebanding
# dengan dasar 2026 (Earth Search v1, tanpa offset). v1 membaca K3/K4 sebagai K1/K2.
METODE_DASAR_TAHUN = "ndvi-median-junijuli-batas-tetap-v2"


def _tulis_json(path, data):
    if not path:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def cmd_areal_terbakar(args, cfg):
    """Delineasi manual areal terbakar di Drive -> docs/status/areal_terbakar.json + docs/data/areal_terbakar.geojson,
    ditambah rekap tahun-tahun sebelumnya dari folder repo [delineasi] tahunan (data/delineasi_tahunan)."""
    from . import delineasi as D
    from . import karhut_tahunan as KT
    k = cfg.get("delineasi", {})
    lama = {}
    if os.path.exists(args.status):
        try:
            lama = json.load(open(args.status, encoding="utf-8"))
        except ValueError:
            lama = {}
    kerja = os.path.join(args.kerja, "delineasi")
    mmdd = k.get("awal_musim", cfg["mingguan"]["awal_musim"])
    mode = k.get("mode", "gabung")
    luas_min = float(k.get("luas_min_ha", 0.01))
    tn_path = _rel(cfg["kawasan"].get("tn", "docs/data/batas_tn.geojson"))
    res_path = _rel(cfg["kawasan"]["resort"])
    folder_th = _rel(args.tahunan or k.get("tahunan", "data/delineasi_tahunan"))
    zon_path = _rel(cfg["kawasan"]["zonasi"]) if cfg["kawasan"].get("zonasi") else None
    if args.lokal:
        sets, sidik = D.kumpulan_lokal(args.lokal), None
    else:
        from .drive import Drive
        drive = Drive()
        fid = drive.path(cfg["drive"].get("delineasi", "delineasi"), cfg["drive"]["folder_id"])
        files = D.daftar_drive(drive, fid)
        # '|bidang': keluaran per bidang (Nov 2026); 'th:': isi folder rekap tahunan dan batas kawasan/resort
        sidik = D.sidik(files, f"{mmdd}|{mode}|{luas_min}|bidang|th:{KT.sidik(folder_th, res_path, tn_path, zon_path)}")
        print(f"folder delineasi: {len(files)} file, sidik {sidik}")
        if sidik == lama.get("sidik") and not args.paksa:
            print("Tidak ada perubahan di folder delineasi, rekap tahunan, maupun batas kawasan.")
            return
        import shutil
        shutil.rmtree(kerja, ignore_errors=True)
        sets = D.unduh_drive(drive, files, kerja)
    hasil, gj = D.olah(sets, tn_path, res_path, mmdd, mode, luas_min)
    gb, baris = D.bidang(sets, tn_path, res_path, mmdd, mode, baris=True)
    n_musim = len(gb["features"])
    musim = int(hasil["awal_musim"][:4]) if hasil.get("awal_musim") else None
    hasil, gb = KT.tambah(hasil, gb, tn_path, res_path, folder_th, KT.dari_bidang(baris, musim) if musim else None, musim,
                          tahunan_path=_rel(args.tahunan_geojson), frekuensi_path=_rel(args.frekuensi), zonasi_path=zon_path,
                          root=ROOT)
    hasil.update(sidik=sidik, diperbarui=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
                 bidang=n_musim, bidang_historis=len(gb["features"]) - n_musim,
                 bidang_file=os.path.relpath(_rel(args.bidang), ROOT))
    D.tulis(hasil, gj, args.status, args.geojson)
    with open(args.bidang, "w", encoding="utf-8") as f:
        json.dump(gb, f, ensure_ascii=False, separators=(",", ":"))
    for p in hasil["peringatan"] + hasil["tahunan"].get("peringatan", []):
        print("peringatan:", p)
    print(f"{hasil['jumlah_delineasi']} tanggal delineasi, terbakar di kawasan {hasil['terbakar_ha']} ha "
          f"(terakhir {hasil['tanggal']}), {len(gj['features'])} poligon, {n_musim} bidang musim ini + "
          f"{hasil['bidang_historis']} bidang tahun sebelumnya -> {args.status}, {args.geojson}, {args.bidang}")
    _cetak_tahunan(hasil)


def _cetak_tahunan(hasil):
    for r in hasil.get("per_tahun", []):
        print(f"  {r['tahun']}: {r['terbakar_ha']} ha di kawasan ({r['persen_kawasan']}%), {r['jumlah_bidang']} bidang"
              + (f", {r['pernah_terbakar_sebelumnya_ha']} ha pernah terbakar sebelumnya" if "pernah_terbakar_sebelumnya_ha" in r else ""))
    b = hasil.get("berulang")
    if b:
        print(f"  {b['tahun'][0]}–{b['tahun'][-1]}: pernah terbakar {b['pernah_ha']} ha ({b['persen_kawasan_pernah']}% kawasan); "
              + ", ".join(f"{x['kali']}x {x['ha']} ha" for x in b["kelas"]))


def cmd_karhut_tahunan(args, cfg):
    """Perbarui rekap tahun-tahun sebelumnya tanpa membaca Drive: memakai status dan bidang musim berjalan yang ada."""
    from . import karhut_tahunan as KT
    if not os.path.exists(args.status):
        sys.exit(f"{args.status} belum ada; jalankan `tambora areal-terbakar` dulu")
    hasil = json.load(open(args.status, encoding="utf-8"))
    gb = json.load(open(args.bidang, encoding="utf-8")) if os.path.exists(args.bidang) else dict(type="FeatureCollection", features=[])
    musim = int(str(hasil.get("awal_musim") or "0")[:4]) or None
    k = cfg.get("delineasi", {})
    tn_path = _rel(cfg["kawasan"].get("tn", "docs/data/batas_tn.geojson"))
    res_path = _rel(cfg["kawasan"]["resort"])
    zon_path = _rel(cfg["kawasan"]["zonasi"]) if cfg["kawasan"].get("zonasi") else None
    hasil, gb = KT.tambah(hasil, gb, tn_path, res_path, _rel(args.tahunan or k.get("tahunan", "data/delineasi_tahunan")),
                          KT.bidang_musim(args.bidang, musim), musim, tahunan_path=_rel(args.tahunan_geojson),
                          frekuensi_path=_rel(args.frekuensi), zonasi_path=zon_path, root=ROOT)
    hasil["bidang_historis"] = sum(1 for f in gb["features"] if (f.get("properties") or {}).get("historis"))
    with open(args.status, "w", encoding="utf-8") as f:
        json.dump(hasil, f, ensure_ascii=False, indent=1)
    with open(args.bidang, "w", encoding="utf-8") as f:
        json.dump(gb, f, ensure_ascii=False, separators=(",", ":"))
    for p in hasil["tahunan"].get("peringatan", []):
        print("peringatan:", p)
    _cetak_tahunan(hasil)


def _token_repo():
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY") or "kopluck8/Simulasi-API-Tambora"
    if not tok:
        sys.exit("perlu GH_TOKEN/GITHUB_TOKEN")
    return tok, repo


def cmd_terbitkan_3d(args, cfg):
    from .tiga_d import terbitkan
    tok, repo = _token_repo()
    if not os.path.exists(args.file):
        print("tidak ada", args.file, "- dilewati")
        return
    terbitkan(args.file, args.id, repo, tok)


def cmd_isi_3d(args, cfg):
    """Buat data 3D untuk simulasi lama di GitHub Release (sim-*) yang belum punya."""
    import re
    import requests
    from .tiga_d import dari_folder, terbitkan, ada
    tok, repo = _token_repo()
    hdr = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"}
    rel = requests.get(f"https://api.github.com/repos/{repo}/releases?per_page=100", headers=hdr, timeout=60).json()
    rel = [r for r in rel if r.get("tag_name", "").startswith("sim-")]
    if args.id:
        rel = [r for r in rel if r["tag_name"] == "sim-" + args.id]
    os.makedirs(args.kerja, exist_ok=True)
    gagal = 0
    for r in rel:
        sid = r["tag_name"][4:]
        if not args.ulang and ada(repo, sid, tok):
            print(sid, "sudah ada")
            continue
        m = re.search(r"```json\s*(.*?)```", r.get("body") or "", re.S)
        web = json.loads(m.group(1)) if m else {}
        mas = web.get("masukan") or {}
        lcp = _rel(cfg["simulasi"].get("lcp_contoh", "contoh/piong_9sep/landscape_prakebakaran_9sep_30m.lcp")) \
            if mas.get("ls") == "contoh" else args.lcp
        aset = {a["name"]: a["browser_download_url"] for a in r.get("assets", [])}
        if "hasil.zip" not in aset or not os.path.exists(lcp):
            print(sid, "dilewati: hasil.zip atau landscape tidak ada")
            continue
        zp = os.path.join(args.kerja, f"{sid}.zip")
        with requests.get(aset["hasil.zip"], timeout=300, stream=True) as q:
            q.raise_for_status()
            with open(zp, "wb") as f:
                for b in q.iter_content(1 << 20):
                    f.write(b)
        cat = None if mas.get("ls") == "contoh" else "elevasi & bahan bakar dari landscape terbaru saat data 3D dibuat"
        try:
            data = dari_folder(zp, lcp, web, mas, cat)
        except Exception as e:
            print(sid, "gagal:", e)
            gagal += 1
            continue
        out = os.path.join(args.kerja, f"{sid}.bin.gz")
        open(out, "wb").write(data)
        print(sid, f"{len(data) / 1e6:.2f} MB")
        terbitkan(out, sid, repo, tok)
    if gagal:
        sys.exit(f"{gagal} simulasi gagal dibuat data 3D-nya")


def _filter_aoi(points, cfg, pad_m=3000.0):
    from pyproj import Transformer
    if not points:
        return []
    a = cfg["aoi"]
    tf = Transformer.from_crs(4326, a["epsg"], always_xy=True)
    x, y = tf.transform([p["lon"] for p in points], [p["lat"] for p in points])
    return [p for p, xi, yi in zip(points, x, y)
            if a["west"] - pad_m <= xi <= a["east"] + pad_m and a["south"] - pad_m <= yi <= a["north"] + pad_m]


def cmd_titik_panas(args, cfg):
    """Impor titik panas (KMZ/KML SiPongi, CSV FIRMS) ke data/titik_panas/titik_panas.geojson."""
    from . import asal as A
    pts, lin, meta = A.baca_hotspot(args.simpan) if os.path.exists(args.simpan) else ([], [], {})
    for f in args.file:
        baru = A.baca_kml(f) if f.lower().endswith((".kmz", ".kml")) else A.baca_csv(f)
        aoi = _filter_aoi(baru, cfg)
        n0 = len(pts)
        pts = A.gabung(pts, aoi)
        lin = A.gabung_lintasan(lin, A.lintasan(baru))
        rentang = [min(p["t"] for p in baru).strftime("%Y-%m-%d %H:%M"), max(p["t"] for p in baru).strftime("%Y-%m-%d %H:%M")] if baru else None
        meta.setdefault("impor", []).append(dict(file=os.path.basename(f), diimpor=dt.date.today().isoformat(), titik=len(baru),
                                                 di_aoi=len(aoi), baru=len(pts) - n0, rentang_wita=rentang))
        print(f"{f}: {len(baru)} titik, {len(aoi)} di sekitar AOI, {len(pts) - n0} baru; lintasan satelit {len(lin)}")
    A.tulis_hotspot(pts, args.simpan, lin, meta)
    print("ditulis", args.simpan, len(pts), "titik")


BBOX_FIRMS = "115.8,-9.2,119.4,-8.0"     # Sumbawa-Lombok: lintasan satelit dari seluruh wilayah, titik disaring ke AOI


def _titik_musim(args, cfg, musim):
    """Titik panas musim lama: arsip NASA FIRMS 1 Jan s.d. 31 Des (atau hari ini) di file titik_panas_<tahun>.geojson.
    Diambil bila file belum ada atau --firms-ulang."""
    from . import asal as A
    from . import firms
    if os.path.exists(args.titik) and not args.firms_ulang:
        return
    if args.tanpa_firms or not firms.key():
        if not os.path.exists(args.titik):
            sys.exit(f"Titik panas {musim} belum ada ({args.titik}) dan FIRMS_MAP_KEY kosong.")
        return
    mulai, sampai = dt.date(musim, 1, 1), min(dt.date(musim, 12, 31), dt.date.today())
    info = {}
    print(f"FIRMS {mulai} s.d. {sampai} (arsip standar + NRT) ...")
    baru = A.ambil_firms(BBOX_FIRMS, mulai, sampai, info=info)
    if not baru:
        sys.exit(f"FIRMS tidak mengembalikan titik panas {musim}.")
    aoi = _filter_aoi(baru, cfg)
    pts = A.gabung([], aoi)
    lin = A.lintasan(baru)
    meta = dict(firms=dict(diperbarui=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
                           sejak=mulai.isoformat(), sampai=sampai.isoformat(), titik_wilayah=len(baru), titik_baru=len(pts),
                           sumber=info.get("sumber")), musim=musim)
    A.tulis_hotspot(pts, args.titik, lin, meta)
    from collections import Counter
    print(f"FIRMS {musim}: {len(baru)} titik di wilayah, {len(pts)} di sekitar AOI; per sensor "
          f"{dict(Counter(p['sensor'] for p in pts))}; lintasan satelit {len(lin)}")


def cmd_asal_api(args, cfg):
    """Pemodelan terbalik: titik dan jam api mulai tiap kejadian dari titik panas + areal terbakar.
    --musim <tahun>: musim lama dari rekap SHP tahunan (bidang historis), titik panas arsip FIRMS tahun itu, dan
    landscape awal kemarau tahun itu (`tambora dasar-tahun`); hasil di file tersendiri (asal_api_<tahun>)."""
    from . import asal as A
    from . import firms
    from .lcp import read_lcp
    musim = int(args.musim) if args.musim else None
    sfx = f"_{musim}" if musim else ""
    args.titik = args.titik or f"data/titik_panas/titik_panas{sfx}.geojson"
    args.status = args.status or f"docs/status/asal_api{sfx}.json"
    args.keluaran = args.keluaran or f"docs/data/asal_api{sfx}"
    args.kerja = args.kerja or f"kerja/asal{sfx}"
    if musim:
        _titik_musim(args, cfg, musim)
    if not os.path.exists(args.titik):
        sys.exit("Belum ada titik panas di " + args.titik)
    pts, lin, meta = A.baca_hotspot(args.titik)
    if not pts:
        sys.exit("Belum ada titik panas di " + args.titik)
    if not musim and not args.tanpa_firms and firms.key():
        sejak = dt.date.fromisoformat(args.firms_sejak) if args.firms_sejak else max(p["t"] for p in pts).date() - dt.timedelta(days=3)
        try:
            baru = A.ambil_firms(BBOX_FIRMS, sejak, dt.date.today())
            n0 = len(pts)
            pts = A.gabung(pts, _filter_aoi(baru, cfg))
            lin = A.gabung_lintasan(lin, A.lintasan(baru))
            meta["firms"] = dict(diperbarui=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
                                 sejak=sejak.isoformat(), titik_baru=len(pts) - n0)
            print(f"FIRMS {sejak} s.d. hari ini: {len(baru)} titik NTB, {len(pts) - n0} baru di sekitar AOI")
            A.tulis_hotspot(pts, args.titik, lin, meta)
        except Exception as e:  # tanpa FIRMS tetap jalan dengan data yang ada
            print("FIRMS gagal, pakai titik panas yang ada:", e)
    dasar_th = None
    if args.lcp:
        ls10 = read_lcp(args.lcp)
        label_ls = os.path.basename(args.lcp)
    else:
        from . import landscape as L
        lay, tr, crs = L.load_base(args.dasar, cfg)
        ls10 = L.to_landscape(lay, tr, crs.to_wkt(), cfg, "Tambora dasar")
        pj = os.path.join(args.dasar, "dasar_tahun.json")
        dasar_th = json.load(open(pj, encoding="utf-8")) if os.path.exists(pj) else None
        if dasar_th:
            j0, j1 = dasar_th.get("jendela") or ["?", "?"]
            label_ls = (f"GeoTIFF awal kemarau {dasar_th.get('tahun')}: savana K1-K4 dari median NDVI Sentinel-2 {j0} s.d. "
                        f"{j1} ({dasar_th.get('citra')} citra, batas kelas tetap); topografi, kanopi, dan hutan dari dasar 2026")
        else:
            label_ls = "GeoTIFF dasar awal kemarau 2026 (Drive/dasar)"
            if musim:
                label_ls += f"; landscape {musim} tidak tersedia, jadi peta bahan bakar 2026 yang dipakai"
                print("PERINGATAN:", label_ls)
    grid = A.Grid(cfg, 3 * ls10.res)
    tn = A.raster_poligon(_rel(cfg["kawasan"].get("tn", "docs/data/batas_tn.geojson")), grid)
    bidang = _rel(args.bidang_areal) if args.bidang_areal else None
    if musim:   # musim lama: hanya bidang rekap SHP tahun itu, tanpa delineasi gabungan/bekas Sentinel-2 musim berjalan
        burn, binfo, satuan = A.areal_terbakar(grid, None, tn, None, bidang=bidang, musim=musim)
    else:
        burn, binfo, satuan = A.areal_terbakar(grid, _rel(args.delineasi), tn, args.bekas_s2, bidang=bidang)
    if musim and not binfo.get("bidang"):
        sys.exit(f"Tidak ada bidang areal terbakar {musim} di {args.bidang_areal}")
    t_min = min(p["t"] for p in pts).date() - dt.timedelta(days=6)
    t_max = min(max(p["t"] for p in pts).date() + dt.timedelta(days=2), dt.date.today())
    cuaca = A.CuacaUji(mulai=t_min, sampai=t_max) if args.cuaca_uji else A.Cuaca(
        os.path.join(args.kerja, "cuaca"), t_min, t_max, cfg["simulasi"]["zona"], cfg["simulasi"]["model_cuaca"])
    fmd, fms = _rel(cfg["kalibrasi"]["fmd"]), _rel(cfg["kalibrasi"]["fms"])
    # ros_adjust_uji (bila ada) hanya dipakai pemodelan terbalik untuk menguji koreksi baru sebelum dipasang ke simulasi
    ra_sim = {int(k): float(v) for k, v in cfg["kalibrasi"].get("ros_adjust", {}).items()}
    uji = cfg["kalibrasi"].get("ros_adjust_uji")
    ra = {int(k): float(v) for k, v in uji.items()} if uji else ra_sim
    if uji:
        print("ros_adjust uji (pemodelan terbalik saja):", ra, "| simulasi:", ra_sim)
    ctx = A.Konteks(cfg, ls10, fmd, fms, ra, pts, lin, burn, tn, cuaca, root=ROOT)
    ctx.satuan = satuan
    if musim:
        # rekap SHP musim lama hanya lengkap di dalam kawasan: di luar kawasan (selain bidang SHP) status terbakar
        # tidak diketahui, jadi tidak dihitung dalam skor bentuk (Sørensen)
        ctx.tahu = tn | burn
    zona = args.zona_luar_tn if args.zona_luar_tn is not None else cfg["kawasan"].get("zona_luar_tn_m")
    evs, info = A.siapkan(ctx, min_ha=args.min_ha, zona_m=None if zona is None or zona < 0 else zona)
    n_pem = A.tandai_pemadaman(ctx, evs, cfg.get("pemadaman", []))
    if n_pem:
        info["kejadian_pemadaman"] = n_pem
        print("pemadaman (catatan lapangan):", ", ".join(ev["id"] for ev in evs if ev.get("pemadaman")))
    lama = {} if args.ulang else A.hasil_lama(args.status, args.keluaran)
    hanya = set(args.hanya.split(",")) if args.hanya else None
    hasil, gagal = A.jalankan(ctx, evs, lama, proses=args.proses, hanya=hanya)
    src = [dict(f) for f in meta.get("impor", [])]
    m = dict(titik_panas=dict(impor=src, firms=meta.get("firms"),
                              rentang_wita=[min(p["t"] for p in pts).strftime("%Y-%m-%d %H:%M"),
                                            max(p["t"] for p in pts).strftime("%Y-%m-%d %H:%M")]),
             areal_terbakar=dict(binfo, file=os.path.relpath(_rel(args.delineasi), ROOT),
                                 file_bidang=os.path.relpath(bidang, ROOT) if bidang and os.path.exists(bidang) else None,
                                 s2=os.path.basename(args.bekas_s2) if args.bekas_s2 else None),
             cuaca="uji (buatan)" if args.cuaca_uji else ("Open-Meteo ERA5 / ERA5-Land (arsip)" if musim else
                                                          "Open-Meteo ERA5 / ERA5-Land (arsip), prakiraan untuk 6 hari terakhir"),
             landscape=label_ls, landscape_tahun=(dasar_th or {}).get("tahun"),
             fmd=cfg["kalibrasi"]["fmd"], fms=cfg["kalibrasi"]["fms"], ros_adjust={str(k): v for k, v in ra.items()},
             musim=musim or int(max(p["t"] for p in pts).year), musim_berjalan=not musim)
    if musim:
        m["areal_terbakar"].update(file=None, sumber=f"rekap SHP tahunan {musim} (data/delineasi_tahunan)",
                                   catatan="di luar kawasan TN hanya bidang SHP; sel lain di luar kawasan tidak diketahui "
                                           "dan tidak dihitung dalam skor bentuk")
    if uji:
        m.update(ros_adjust_uji=True, ros_adjust_simulasi={str(k): v for k, v in ra_sim.items()})
    A.tulis_hasil(ctx, evs, info, hasil, gagal, args.status, args.keluaran, meta=m)


def cmd_asal_api_musim(args, cfg):
    """Ringkasan Asal Api per musim (asal_api.json + asal_api_<tahun>.json) dan kalibrasi gabungan lintas musim."""
    from . import asal as A
    ra = {str(int(k)): float(v) for k, v in cfg["kalibrasi"].get("ros_adjust", {}).items()}
    d = A.indeks_musim(ROOT, ra)
    _tulis_json(_rel(args.out) if not os.path.isabs(args.out) else args.out, d)
    print(f"{args.out}: musim {[m['musim'] for m in d['musim']]}; kalibrasi gabungan "
          f"{json.dumps({k: v for k, v in (d.get('gabungan') or {}).items() if k in ('n', 'global_faktor', 'saran_ros_adjust')})}")


def cmd_drive_auth(args, cfg):
    from .drive import authorize_interactive
    tok = authorize_interactive(args.client_id, args.client_secret)
    print("\nRefresh token (simpan sebagai secret GDRIVE_REFRESH_TOKEN di GitHub):\n" + tok)


def cmd_validasi(args, cfg):
    import rasterio
    from .lcp import Landscape
    from .geo import read_polygons
    from .validate import evaluate
    with rasterio.open(args.waktu_tiba) as d:
        a = d.read(1).astype(np.float32)
        a[a < 0] = np.nan
        ls = Landscape(d.transform.c, d.transform.f, d.transform.a, {"elev": a})
    x, y = map(float, args.xy.split(","))
    print(json.dumps(evaluate(a, read_polygons(args.bekas), ls, x, y), indent=1))


def main(argv=None):
    p = argparse.ArgumentParser(prog="tambora", description="Simulasi rambatan api savana TN Tambora")
    p.add_argument("--config", help="file konfigurasi (bawaan config/tambora.toml)")
    sp = p.add_subparsers(dest="cmd", required=True)

    def common(q):
        q.add_argument("--lcp", required=True, help="landscape .lcp")
        g = q.add_mutually_exclusive_group(required=True)
        g.add_argument("--api", help="titik/poligon api (.shp atau .geojson, UTM 50S)")
        g.add_argument("--xy", help="titik api 'x,y' UTM 50S")
        g.add_argument("--latlon", help="titik api 'lintang,bujur' desimal, mis. -8.2585,118.1506")
        q.add_argument("--radius-km", type=float, help="potong Analysis Area persegi sekitar titik api")
        q.add_argument("--buffer", type=float, default=0, help="buffer titik api (m)")
        q.add_argument("--bbox", help="Analysis Area 'barat,selatan,timur,utara' (UTM)")
        q.add_argument("--res", type=float, help="resolusi hitung (m), mis. 30 untuk AOI penuh")
        q.add_argument("--fmd"), q.add_argument("--fms")
        q.add_argument("--angin", default="otomatis", choices=["otomatis", "medan", "windninja", "seragam"])
        q.add_argument("--mesh", type=float, default=100, help="resolusi mesh WindNinja (m)")
        q.add_argument("--interval", type=float, default=60, help="interval perimeter (menit)")
        q.add_argument("--validasi", help="poligon bekas terbakar untuk dibandingkan (.shp)")
        q.add_argument("--tajuk", default="finney", choices=["finney", "scott", "tanpa"],
                       help="metode api tajuk FlamMap: Finney (1998), Scott/Reinhardt (2001), atau tanpa api tajuk")
        q.add_argument("--web", action="store_true", help="tulis juga overlay PNG + web.json + hasil.zip untuk halaman peta")
        q.add_argument("--out", required=True)

    q = sp.add_parser("mtt", help="seperti MTT FlamMap: angin & kadar air tetap")
    common(q)
    q.add_argument("--kecepatan", type=float, required=True, help="angin 20-ft km/j")
    q.add_argument("--arah", type=float, required=True, help="arah ASAL angin (derajat)")
    q.add_argument("--menit", type=float, default=480)
    q.set_defaults(f=cmd_mtt)

    q = sp.add_parser("farsite", help="seperti FARSITE: cuaca & angin per jam dari .wxs / ERA5")
    common(q)
    q.add_argument("--wxs", help=".wxs (kosong = unduh otomatis dari Open-Meteo di titik api)")
    q.add_argument("--mulai", required=True, help="'2026-09-09 13:00' waktu lokal (sesuai .wxs)")
    q.add_argument("--jam", type=float, default=24)
    q.add_argument("--kondisi-mulai", help="awal conditioning kadar air (bawaan = awal .wxs)")
    q.add_argument("--burn", type=float, nargs=2, default=[0, 24], help="burn period jam_mulai jam_akhir")
    q.add_argument("--kadar-air-tetap", action="store_true", help="pakai .fms apa adanya")
    q.add_argument("--kecepatan", type=float, help="paksa kecepatan angin (km/j) untuk semua jam")
    q.add_argument("--arah", type=float, help="paksa arah asal angin untuk semua jam")
    q.set_defaults(f=cmd_farsite)

    q = sp.add_parser("wxs", help="buat .wxs dari ERA5/ECMWF (Open-Meteo)")
    q.add_argument("--lat", type=float, default=-8.2585), q.add_argument("--lon", type=float, default=118.1506)
    q.add_argument("--mulai", required=True), q.add_argument("--sampai")
    q.add_argument("--zona", default="WITA"), q.add_argument("--model", default="best_match")
    q.add_argument("--elevasi", type=float), q.add_argument("--tanpa-kondisi", action="store_true")
    q.add_argument("--out", required=True)
    q.set_defaults(f=cmd_wxs)

    q = sp.add_parser("landscape-dasar", help="buat .lcp dari GeoTIFF dasar")
    q.add_argument("--dasar", required=True), q.add_argument("--out", required=True)
    q.set_defaults(f=cmd_landscape_dasar)

    q = sp.add_parser("update-mingguan", aliases=["update-landscape"],
                     help="perbarui landscape dari Sentinel-2 (tiap ada citra baru) dan simpan ke Drive")
    q.add_argument("--tanggal"), q.add_argument("--kerja", default="kerja")
    q.add_argument("--lokal-dasar", help="folder GeoTIFF dasar lokal (lewati unduh dari Drive)")
    q.add_argument("--tanpa-drive", action="store_true"), q.add_argument("--status")
    q.add_argument("--tanpa-unggah", action="store_true", help="uji: jangan unggah hasil ke Drive")
    q.add_argument("--simpan-komposit", metavar="DIR", help="diagnostik: simpan median NBR/NDVI tiap jendela (30 m) ke DIR")
    q.add_argument("--mulai-ulang", action="store_true", help="abaikan status lama, hitung ulang sejak awal musim")
    q.set_defaults(f=cmd_update)

    q = sp.add_parser("cek-citra", help="ada citra Sentinel-2 baru sejak update landscape terakhir?")
    q.add_argument("--status", default="docs/status/landscape_terbaru.json")
    q.set_defaults(f=cmd_cek_citra)

    q = sp.add_parser("ambil-landscape", help="unduh landscape terbaru dari Drive")
    q.add_argument("--out", default="kerja/terbaru")
    q.add_argument("--tahun", type=int, help="musim lama: landscape awal kemarau tahun ini (Drive dasar/tahunan/<tahun>)")
    q.add_argument("--sebelum", help="dengan --tahun: bidang tahun itu yang terbakar pada bulan sebelum tanggal ini = fuel 99")
    q.add_argument("--bidang", default="docs/data/areal_terbakar_bidang.geojson")
    q.set_defaults(f=cmd_ambil_landscape)

    q = sp.add_parser("ambil-dasar", help="unduh GeoTIFF dasar (dan bekas terbakar Sentinel-2) dari Drive")
    q.add_argument("--out", default="kerja/dasar")
    q.add_argument("--bekas", help="simpan juga bekas_terbakar_musim.tif ke path ini")
    q.set_defaults(f=cmd_ambil_dasar)

    q = sp.add_parser("unggah", help="unggah file/folder ke Drive")
    q.add_argument("file", nargs="+"), q.add_argument("--ke", required=True, help="folder tujuan di Drive, mis. dasar")
    q.set_defaults(f=cmd_unggah)

    q = sp.add_parser("areal-terbakar", help="rekap + GeoJSON areal terbakar dari SHP delineasi manual di Drive")
    q.add_argument("--status", default="docs/status/areal_terbakar.json")
    q.add_argument("--geojson", default="docs/data/areal_terbakar.geojson")
    q.add_argument("--bidang", default="docs/data/areal_terbakar_bidang.geojson", help="bidang delineasi apa adanya (tidak digabung)")
    q.add_argument("--kerja", default="kerja")
    q.add_argument("--lokal", help="uji: baca folder lokal, bukan Drive")
    q.add_argument("--paksa", action="store_true", help="olah ulang walau isi folder Drive tidak berubah")
    q.add_argument("--tahunan", help="folder rekap tahunan (bawaan: [delineasi] tahunan = data/delineasi_tahunan)")
    q.add_argument("--tahunan-geojson", default="docs/data/areal_terbakar_tahunan.geojson")
    q.add_argument("--frekuensi", default="docs/data/areal_terbakar_frekuensi.geojson")
    q.set_defaults(f=cmd_areal_terbakar)

    q = sp.add_parser("karhut-tahunan", help="perbarui rekap tahun-tahun sebelumnya (data/delineasi_tahunan) tanpa Drive")
    q.add_argument("--status", default="docs/status/areal_terbakar.json")
    q.add_argument("--bidang", default="docs/data/areal_terbakar_bidang.geojson")
    q.add_argument("--tahunan", help="folder rekap tahunan (bawaan: [delineasi] tahunan = data/delineasi_tahunan)")
    q.add_argument("--tahunan-geojson", default="docs/data/areal_terbakar_tahunan.geojson")
    q.add_argument("--frekuensi", default="docs/data/areal_terbakar_frekuensi.geojson")
    q.set_defaults(f=cmd_karhut_tahunan)

    q = sp.add_parser("terbitkan-3d", help="simpan data3d.bin.gz ke cabang hasil-3d (tab 3D halaman simulasi)")
    q.add_argument("file"), q.add_argument("--id", required=True)
    q.set_defaults(f=cmd_terbitkan_3d)

    q = sp.add_parser("isi-3d", help="buat data 3D untuk simulasi lama di GitHub Release")
    q.add_argument("--lcp", default="kerja/terbaru/landscape_terbaru_10m.lcp", help="landscape untuk elevasi & fuel")
    q.add_argument("--id", help="satu simulasi saja (tanpa awalan sim-)")
    q.add_argument("--ulang", action="store_true", help="buat ulang walau sudah ada")
    q.add_argument("--kerja", default="kerja/isi3d")
    q.set_defaults(f=cmd_isi_3d)

    q = sp.add_parser("titik-panas", help="impor titik panas KMZ/KML SiPongi atau CSV FIRMS")
    q.add_argument("file", nargs="+")
    q.add_argument("--simpan", default="data/titik_panas/titik_panas.geojson")
    q.set_defaults(f=cmd_titik_panas)

    q = sp.add_parser("asal-api", help="pemodelan terbalik: titik dan jam api mulai tiap kejadian")
    q.add_argument("--musim", type=int, help="musim lama (tahun), mis. 2023: bidang rekap SHP tahun itu, titik panas arsip "
                   "FIRMS, landscape `dasar-tahun`; hasil di asal_api_<tahun>")
    q.add_argument("--titik", help="penyimpanan titik panas (bawaan data/titik_panas/titik_panas[_<tahun>].geojson)")
    q.add_argument("--firms-ulang", action="store_true", help="--musim: ambil ulang titik panas FIRMS walau file sudah ada")
    q.add_argument("--dasar", default="kerja/dasar", help="folder GeoTIFF dasar (landscape awal musim)")
    q.add_argument("--lcp", help="atau landscape .lcp 10 m awal musim (tanpa bekas terbakar)")
    q.add_argument("--delineasi", default="docs/data/areal_terbakar.geojson")
    q.add_argument("--bidang-areal", default="docs/data/areal_terbakar_bidang.geojson",
                   help="bidang delineasi apa adanya (dari `tambora areal-terbakar`); kosong = pakai delineasi gabungan")
    q.add_argument("--bekas-s2", help="bekas_terbakar_musim.tif (Sentinel-2) untuk areal di luar kawasan TN")
    q.add_argument("--status", help="bawaan docs/status/asal_api[_<tahun>].json")
    q.add_argument("--keluaran", help="bawaan docs/data/asal_api[_<tahun>]")
    q.add_argument("--kerja", help="bawaan kerja/asal[_<tahun>]")
    q.add_argument("--proses", type=int, default=max(1, min(4, os.cpu_count() or 1)))
    q.add_argument("--min-ha", type=float, default=1.0, help="luas areal terbakar minimal per kejadian")
    q.add_argument("--zona-luar-tn", type=float, help="kejadian di luar TN hanya dihitung bila <= meter ini dari batas TN "
                   "(bawaan: [kawasan] zona_luar_tn_m; -1 = tanpa batas)")
    q.add_argument("--hanya", help="id kejadian dipisah koma (lainnya diambil dari hasil lama)")
    q.add_argument("--ulang", action="store_true", help="hitung ulang semua kejadian (abaikan cache)")
    q.add_argument("--tanpa-firms", action="store_true", help="jangan tambah titik panas dari FIRMS")
    q.add_argument("--firms-sejak", help="tanggal awal pengambilan FIRMS (bawaan: 3 hari sebelum titik terakhir)")
    q.add_argument("--cuaca-uji", action="store_true", help="uji tanpa jaringan: cuaca buatan")
    q.set_defaults(f=cmd_asal_api)

    q = sp.add_parser("asal-api-musim", help="ringkasan Asal Api semua musim + kalibrasi gabungan (docs/status/asal_api_musim.json)")
    q.add_argument("--out", default="docs/status/asal_api_musim.json")
    q.set_defaults(f=cmd_asal_api_musim)

    q = sp.add_parser("dasar-tahun", help="landscape awal kemarau tahun lain (Sentinel-2 Juni-Juli, batas kelas K1-K4 tetap)")
    q.add_argument("--tahun", type=int, required=True)
    q.add_argument("--dasar", default="kerja/dasar", help="GeoTIFF dasar 2026 (dari `ambil-dasar`)")
    q.add_argument("--out", help="folder hasil (bawaan kerja/dasar_<tahun>)")
    q.add_argument("--status", help="ringkasan (bawaan docs/status/landscape_<tahun>.json; kosong = tidak ditulis)")
    q.add_argument("--bidang", default="docs/data/areal_terbakar_bidang.geojson", help="bidang areal terbakar (bulan terbakar)")
    q.add_argument("--dari", default="06-01", help="awal jendela citra (BB-HH)")
    q.add_argument("--sampai", default="07-31", help="akhir jendela citra (BB-HH)")
    q.add_argument("--slot", type=int, default=24, help="maks. pengamatan cerah per piksel untuk median (73 MB per slot)")
    q.add_argument("--drive", action="store_true", help="pakai hasil di Drive dasar/tahunan/<tahun> bila ada; unggah hasil baru")
    q.add_argument("--ulang", action="store_true", help="hitung ulang walau sudah ada di Drive")
    q.set_defaults(f=cmd_dasar_tahun)

    q = sp.add_parser("drive-auth", help="sekali saja: dapatkan refresh token Google Drive")
    q.add_argument("--client-id", required=True), q.add_argument("--client-secret", required=True)
    q.set_defaults(f=cmd_drive_auth)

    q = sp.add_parser("validasi", help="Sørensen & arah terhadap bekas terbakar")
    q.add_argument("--waktu-tiba", required=True), q.add_argument("--bekas", required=True)
    q.add_argument("--xy", required=True)
    q.set_defaults(f=cmd_validasi)

    args = p.parse_args(argv)
    cfg = load_cfg(args.config)
    return args.f(args, cfg)


if __name__ == "__main__":
    main()
