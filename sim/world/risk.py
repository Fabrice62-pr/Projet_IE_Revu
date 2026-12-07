"""Carte du risque de départ de feu (probabilité relative d'éclosion par cellule de forêt).

Modèle d'hypothèse, faute d'historique des feux géolocalisé (à remplacer par les points d'éclosion du HCEFLCD
s'ils deviennent disponibles) : au Maroc comme dans tout le bassin méditerranéen, l'immense majorité des feux
de forêt est d'origine humaine. Le risque d'une cellule est donc le produit
  - de la pression humaine : densité des routes et pistes (décroissance exponentielle, 300 m), sites de
    visiteurs (campings, aires de pique-nique, belvédères ; 600 m) et lisière des zones bâties (800 m) ;
  - de la sensibilité du combustible : forêt claire 0,8, forêt dense 1,0 (seules les cellules de forêt
    peuvent être tirées comme départ de feu dans la simulation), réduite pour la végétation enclavée dans le
    bâti (jardins et parcs : feux urbains, traités par les pompiers et non par les drones) ;
  - les rues urbaines comptent peu dans la pression humaine (le bâti est déjà pris en compte).
Valeurs relatives (somme = 1 sur la forêt) ; les noyaux sont appliqués par convolution FFT.
"""
from __future__ import annotations

import json
import math

import numpy as np

DRIVABLE = {"principale", "secondaire", "tertiaire", "urbaine", "piste"}
ROAD_WEIGHT = {"principale": 1.5, "secondaire": 1.3, "tertiaire": 1.0, "urbaine": 0.15, "piste": 1.0, "sentier": 0.6}
FUEL_WEIGHT = {4: 0.8, 5: 1.0}
PARTS = {"routes": (0.5, 300.0), "visiteurs": (0.3, 600.0), "bati": (0.2, 800.0)}   # poids, distance caractéristique


def road_mask(world, classes=DRIVABLE, weighted: bool = False) -> np.ndarray:
    """Cellules traversées par une voie des classes données (poids de la classe si weighted)."""
    m = np.zeros((world.rows, world.cols), np.float32)
    gj = json.loads((world.dir / "osm" / "routes.geojson").read_text(encoding="utf-8"))
    for f in gj["features"]:
        cls = f["properties"].get("classe")
        if cls not in classes:
            continue
        val = ROAD_WEIGHT.get(cls, 1.0) if weighted else 1.0
        geom = f["geometry"]
        lines = [geom["coordinates"]] if geom["type"] == "LineString" else geom["coordinates"]
        for line in lines:
            for (lo1, la1), (lo2, la2) in zip(line, line[1:]):
                x1, z1 = world.frame.to_xz(la1, lo1)
                x2, z2 = world.frame.to_xz(la2, lo2)
                n = max(1, int(math.hypot(x2 - x1, z2 - z1) / (world.cell / 2)))
                t = np.linspace(0, 1, n + 1)
                rr = ((z1 + (z2 - z1) * t - world.z0) // world.cell).astype(int)
                cc = ((x1 + (x2 - x1) * t - world.x0) // world.cell).astype(int)
                ok = (rr >= 0) & (rr < world.rows) & (cc >= 0) & (cc < world.cols)
                m[rr[ok], cc[ok]] = np.maximum(m[rr[ok], cc[ok]], val)
    return m


URBAN_LANDUSE = {"residential", "industrial", "commercial", "retail", "cemetery", "military"}


def urban_mask(world) -> np.ndarray:
    """Tissu urbain (0-1) : zones bâties OSM (résidentiel...), bâti WorldCover, densité de rues urbaines.
    Ifrane est une ville-jardin que la couverture satellite classe surtout en « arbres »."""
    from PIL import Image, ImageDraw
    img = Image.new("L", (world.cols, world.rows), 0)
    draw = ImageDraw.Draw(img)
    gj = json.loads((world.dir / "osm" / "occupation.geojson").read_text(encoding="utf-8"))
    for f in gj["features"]:
        if f["properties"].get("type") not in URBAN_LANDUSE:
            continue
        geom = f["geometry"]
        polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"] if geom["type"] == "MultiPolygon" else []
        for poly in polys:
            pts = []
            for lon, lat in poly[0]:
                x, z = world.frame.to_xz(lat, lon)
                pts.append(((x - world.x0) / world.cell, (z - world.z0) / world.cell))
            if len(pts) >= 3:
                draw.polygon(pts, fill=255)
    zones = np.asarray(img, np.float32) / 255.0
    streets = road_mask(world, {"urbaine"})
    density = smooth(streets, world.cell, 120.0) / smooth(np.ones_like(streets), world.cell, 120.0)
    return np.maximum.reduce([zones, (world.landcover == 50).astype(np.float32), np.clip(density / 0.25, 0, 1)])


def smooth(src: np.ndarray, cell: float, scale_m: float) -> np.ndarray:
    """Convolution par un noyau exp(-d / scale) (FFT, bords à zéro)."""
    k = int(math.ceil(4 * scale_m / cell))
    y, x = np.mgrid[-k:k + 1, -k:k + 1]
    ker = np.exp(-np.hypot(x, y) * cell / scale_m).astype(np.float32)
    H, W = src.shape[0] + 2 * k, src.shape[1] + 2 * k
    sh = (int(2 ** math.ceil(math.log2(H))), int(2 ** math.ceil(math.log2(W))))
    out = np.fft.irfft2(np.fft.rfft2(src, sh) * np.fft.rfft2(ker, sh), sh)
    return out[k:k + src.shape[0], k:k + src.shape[1]].astype(np.float32)


def _norm(a: np.ndarray, mask: np.ndarray) -> np.ndarray:
    ref = float(np.percentile(a[mask], 99)) if mask.any() else 0.0
    return np.clip(a / ref, 0, 1) if ref > 0 else np.zeros_like(a)


def risk_map(world) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """(risque relatif par cellule, somme 1 sur la forêt ; composantes normalisées 0-1)."""
    forest = world.fuel >= 4
    roads = road_mask(world, DRIVABLE | {"sentier"}, weighted=True)
    sites = np.zeros_like(roads)
    for s in world.places.get("sites_visiteurs", []):
        r, c = world.rc(*world.frame.to_xz(s["lat"], s["lon"]))
        if world.inside(r, c):
            sites[r, c] += 1.0
    built = world.urban if hasattr(type(world), "urban") else urban_mask(world)
    comp = {"routes": _norm(smooth(roads, world.cell, PARTS["routes"][1]), forest),
            "visiteurs": _norm(smooth(sites, world.cell, PARTS["visiteurs"][1]), forest),
            "bati": _norm(smooth(built, world.cell, PARTS["bati"][1]), forest)}
    human = sum(PARTS[k][0] * v for k, v in comp.items())
    fuel = np.zeros(forest.shape, np.float32)
    for f, w in FUEL_WEIGHT.items():
        fuel[world.fuel == f] = w
    # végétation au milieu du bâti (jardins, parcs urbains) : feux urbains, hors du champ des drones
    fuel *= np.clip(1.0 - built, 0.1, 1.0)
    risk = (0.05 + human) * fuel                 # plancher : un feu reste possible loin de tout accès
    total = float(risk.sum())
    return (risk / total if total > 0 else risk).astype(np.float32), comp
