"""Rendus du relief d'un paquet monde, à partir de son modèle de terrain (grids.npz) — sans réseau.

    python tools/render_relief.py ifrane

Écrit dans data/world/<zone>/render/ (et met à jour meta.json) :
    relief.png        teinte d'altitude ombrée (fond hors ligne), 15 m par pixel
    ombrage.png       ombrage seul : noir et blanc transparents, à poser sur une photo satellite, 10 m par pixel
    pentes.png        fortes pentes (20°, 25°, 30° et plus), 10 m par pixel
    courbes.geojson   courbes de niveau tous les 50 m (« maitre » : tous les 100 m, cotées)
    sommets.geojson   principaux sommets, avec leur altitude (et leur nom s'il est dans OpenStreetMap)

Le modèle Copernicus est à 30 m : le suréchantillonnage (cubique) lisse l'affichage, il n'ajoute aucun détail
réel (une falaise étroite reste adoucie). La simulation utilise toujours le modèle d'origine.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import zlib
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
PAS, MAITRE = 50, 100                      # équidistance des courbes (m)
# seuil (°), couleur : violets, à ne pas confondre avec le feu (orange et rouge)
PENTES = ((20, (190, 150, 255, 80)), (25, (160, 90, 250, 125)), (30, (130, 40, 235, 175)))
# teintes d'altitude (du fond de vallée au sommet) : vert, ocre, brun, gris clair
TEINTES = np.array([[62, 104, 74], [112, 138, 84], [176, 164, 104], [168, 122, 80], [150, 112, 96], [222, 216, 208]], np.float64)


def write_png(path: Path, img: np.ndarray) -> None:
    """PNG RGB ou RGBA 8 bits sans dépendance externe (filtre « Up » : différences avec la ligne du dessus)."""
    h, w, n = img.shape
    up = img.copy()
    up[1:] = img[1:] - img[:-1]                      # modulo 256
    raw = b"".join(b"\x02" + up[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, {3: 2, 4: 6}[n], 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def gaussian(a: np.ndarray, sigma: float) -> np.ndarray:
    k = int(3 * sigma + 0.5)
    g = np.exp(-0.5 * (np.arange(-k, k + 1) / sigma) ** 2)
    g /= g.sum()
    for axis in (0, 1):
        pad = [(k, k) if ax == axis else (0, 0) for ax in (0, 1)]
        p = np.pad(a, pad, mode="edge")
        a = sum(w * (p[i:i + a.shape[0]] if axis == 0 else p[:, i:i + a.shape[1]]) for i, w in enumerate(g))
    return a


def upsample(a: np.ndarray, n: int) -> np.ndarray:
    """Suréchantillonnage cubique (Catmull-Rom) d'un facteur n ; chaque cellule devient n x n pixels."""
    for axis in (0, 1):
        m = a.shape[axis]
        pos = (np.arange(m * n) + 0.5) / n - 0.5
        i = np.floor(pos).astype(int)
        t = pos - i
        w = (((-0.5 * t + 1.0) * t - 0.5) * t, (1.5 * t - 2.5) * t * t + 1.0,
             ((-1.5 * t + 2.0) * t + 0.5) * t, (0.5 * t - 0.5) * t * t)
        out = 0.0
        for k in range(4):
            part = np.take(a, np.clip(i + k - 1, 0, m - 1), axis=axis)
            out = out + part * (w[k][:, None] if axis == 0 else w[k][None, :])
        a = out
    return a


def hillshade(dem: np.ndarray, cell: float, z: float) -> np.ndarray:
    """Ombrage multidirectionnel 0..1 (lumière principale au nord-ouest), relief exagéré z fois."""
    gy, gx = np.gradient(dem, cell)
    dzdx, dzdn = gx * z, -gy * z                     # ligne 0 au nord : d/dnord = -d/dligne
    norm = np.sqrt(dzdx ** 2 + dzdn ** 2 + 1.0)
    nx, ny, nz = -dzdx / norm, -dzdn / norm, 1.0 / norm
    out = np.zeros_like(dem)
    for az, alt, w in ((315, 40, 0.6), (270, 45, 0.2), (360, 45, 0.2)):
        a, h = math.radians(az), math.radians(alt)
        lx, ly, lz = math.sin(a) * math.cos(h), math.cos(a) * math.cos(h), math.sin(h)
        out += w * np.clip(nx * lx + ny * ly + nz * lz, 0, 1)
    return out


def shading(dem: np.ndarray, cell: float, z: float = 3.0) -> np.ndarray:
    """Ombrage centré sur 0 (terrain plat) : négatif à l'ombre, positif au soleil ; les crêtes sont un peu
    éclaircies et les vallées assombries (relief local à 500 m), pour que les formes douces se lisent aussi."""
    flat = float(hillshade(np.zeros((3, 3)), cell, z)[1, 1])
    hs = hillshade(dem, cell, z) - flat
    local = dem - gaussian(dem, 500.0 / cell)
    return hs + 0.12 * np.tanh(local / 45.0)


def hypsometric(dem: np.ndarray, lo: float, hi: float) -> np.ndarray:
    pos = np.clip((dem - lo) / max(hi - lo, 1), 0, 1) * (len(TEINTES) - 1)
    i = np.clip(pos.astype(int), 0, len(TEINTES) - 2)
    f = (pos - i)[..., None]
    return TEINTES[i] * (1 - f) + TEINTES[i + 1] * f


def simplify(p: np.ndarray, tol: float) -> np.ndarray:
    """Douglas-Peucker (itératif)."""
    keep = np.zeros(len(p), bool)
    keep[[0, -1]] = True
    stack = [(0, len(p) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        d = p[b] - p[a]
        n = math.hypot(*d)
        q = p[a + 1:b] - p[a]
        dist = np.abs(d[0] * q[:, 1] - d[1] * q[:, 0]) / n if n > 1e-9 else np.hypot(q[:, 0], q[:, 1])
        k = int(np.argmax(dist))
        if dist[k] > tol:
            keep[a + 1 + k] = True
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return p[keep]


def contours(dem: np.ndarray, g: dict) -> dict:
    """Courbes de niveau (terrain légèrement lissé), boucles de moins de 400 m écartées."""
    from contourpy import contour_generator
    cell = g["cellule_m"]
    gen = contour_generator(z=gaussian(dem, 1.5))
    feats = []
    for alt in range(int(math.ceil(dem.min() / PAS)) * PAS, int(dem.max()) + 1, PAS):
        for line in gen.lines(alt):
            p = np.asarray(line) * cell
            if len(p) < 4 or np.hypot(*np.diff(p, axis=0).T).sum() < 400:
                continue
            p = simplify(p, 6.0) / cell
            lon = g["ouest"] + (p[:, 0] + 0.5) * g["dlon"]
            lat = g["nord"] - (p[:, 1] + 0.5) * g["dlat"]
            feats.append({"type": "Feature", "properties": {"alt": alt, "maitre": alt % MAITRE == 0},
                          "geometry": {"type": "LineString",
                                       "coordinates": [[round(float(x), 5), round(float(y), 5)] for x, y in zip(lon, lat)]}})
    return {"type": "FeatureCollection", "features": feats}


def summits(dem: np.ndarray, g: dict, pois: Path, radius_m: float = 900.0, n_max: int = 40) -> dict:
    """Points plus hauts que tout ce qui les entoure à 900 m, à 45 m au moins au-dessus du terrain moyen voisin."""
    cell = g["cellule_m"]
    k = int(radius_m / cell)
    names = []
    if pois.exists():
        for f in json.loads(pois.read_text(encoding="utf-8"))["features"]:
            if f["properties"].get("valeur") == "peak" and f["properties"].get("nom"):
                names.append((f["properties"]["nom"], *f["geometry"]["coordinates"]))
    d = gaussian(dem, 1.0)
    c = d[1:-1, 1:-1]
    local = np.ones_like(c, bool)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                local &= c >= d[1 + dr:d.shape[0] - 1 + dr, 1 + dc:d.shape[1] - 1 + dc]
    out = []
    for r, col in np.argwhere(local) + 1:
        if not (5 <= r < d.shape[0] - 5 and 5 <= col < d.shape[1] - 5):
            continue
        win = d[max(r - k, 0):r + k + 1, max(col - k, 0):col + k + 1]
        if d[r, col] < win.max() - 1e-6 or d[r, col] - win.mean() < 45:
            continue
        w = dem[r - 2:r + 3, col - 2:col + 3]
        out.append((float(d[r, col] - win.mean()), float(w.max()), int(r), int(col)))
    feats = []
    for _, alt, r, col in sorted(out, reverse=True)[:n_max]:
        lon, lat = g["ouest"] + (col + 0.5) * g["dlon"], g["nord"] - (r + 0.5) * g["dlat"]
        nom = next((n for n, lo, la in names if math.hypot((lo - lon) * g["m_par_deg_lon"], (la - lat) * g["m_par_deg_lat"]) < 500), None)
        feats.append({"type": "Feature", "properties": {"alt": round(alt), "nom": nom},
                      "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]}})
    return {"type": "FeatureCollection", "features": feats}


def render(out: Path, dem: np.ndarray, g: dict) -> dict:
    """Écrit les rendus du relief dans out/render. Retourne l'entrée « relief » de meta.json."""
    dem = dem.astype(np.float64)
    cell = float(g["cellule_m"])
    (out / "render").mkdir(exist_ok=True)
    lo, hi = float(np.percentile(dem, 0.5)), float(np.percentile(dem, 99.8))

    d2 = upsample(dem, 2)
    rgb = hypsometric(d2, lo, hi) * (0.86 + 1.15 * shading(d2, cell / 2))[..., None]
    write_png(out / "render" / "relief.png", (np.clip(rgb, 0, 251) / 4 + 0.5).astype(np.uint8) * 4)   # 64 niveaux : plus léger

    d3 = upsample(gaussian(dem, 0.6), 3)
    s = np.round(shading(d3, cell / 3) * 60) / 60                # paliers fins : image bien plus légère
    img = np.zeros(d3.shape + (4,), np.uint8)
    img[..., :3] = np.where(s[..., None] > 0, 255, 0)
    img[..., 3] = np.clip(np.where(s > 0, s * 260, -s * 400), 0, 215).astype(np.uint8)
    write_png(out / "render" / "ombrage.png", img)

    gy, gx = np.gradient(d3, cell / 3)
    slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    img = np.zeros(d3.shape + (4,), np.uint8)
    for deg, col in PENTES:
        img[slope >= deg] = col
    write_png(out / "render" / "pentes.png", img)

    cv = contours(dem, g)
    (out / "render" / "courbes.geojson").write_text(json.dumps(cv, separators=(",", ":")), encoding="utf-8")
    so = summits(dem, g, out / "osm" / "pois.geojson")
    (out / "render" / "sommets.geojson").write_text(json.dumps(so, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"   {len(cv['features'])} courbes, {sum(len(f['geometry']['coordinates']) for f in cv['features'])} points, "
          f"{len(so['features'])} sommets")
    return {"teintes": [[int(c) for c in t] for t in TEINTES], "altitude_min": round(lo), "altitude_max": round(hi),
            "equidistance_m": PAS, "pentes_deg": [d for d, _ in PENTES]}


FICHIERS = {"relief": "render/relief.png", "ombrage": "render/ombrage.png", "pentes": "render/pentes.png",
            "courbes": "render/courbes.geojson", "sommets": "render/sommets.geojson"}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("zone", help="nom du dossier dans data/world/")
    args = ap.parse_args()
    out = ROOT / "data" / "world" / args.zone
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    with np.load(out / "grids.npz") as z:
        dem = z["dem"]
    meta["relief"] = render(out, dem, meta["grille"])
    meta["fichiers"]["rendus"].update(FICHIERS)
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
