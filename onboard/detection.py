"""Détection de points chauds sur une image thermique et géolocalisation du pixel — code partagé entre
la simulation et le drone réel.

Image : matrice (lignes, colonnes) de températures en °C (MLX90640 : 24 × 32), ligne 0 en haut.
Point chaud : pixels nettement au-dessus du fond (médiane de l'image) ET au-dessus d'un seuil absolu.
Un feu de forêt sature le MLX90640 (300 °C) même s'il n'occupe qu'une fraction du pixel.

Géolocalisation (drone réel) : direction du pixel (champ de vision, inclinaison de la caméra, cap
du drone), intersection avec un sol supposé plat à la hauteur sol courante (TERRAIN_REPORT
d'ArduPilot, ou hauteur relative au décollage à défaut). Erreur ~ (pente du terrain) × distance.
"""
from __future__ import annotations

import math

import numpy as np

EARTH_M_PER_DEG_LAT = 110_900.0


def find_hotspot(img: np.ndarray, margin_k: float = 35.0, min_c: float = 90.0) -> dict | None:
    """Pixel le plus chaud s'il dépasse le fond de margin_k ET min_c °C ; None sinon."""
    bg = float(np.median(img))
    thr = max(bg + margin_k, min_c)
    hot = img > thr
    if not hot.any():
        return None
    row, col = np.unravel_index(int(np.argmax(img)), img.shape)
    temp = float(img[row, col])
    conf = min(0.99, 0.6 + (temp - thr) / 300.0 + 0.05 * int(hot.sum()))
    return {"row": int(row), "col": int(col), "temp_c": round(temp, 1), "pixels": int(hot.sum()),
            "background_c": round(bg, 1), "threshold_c": round(thr, 1), "confidence": round(conf, 2)}


def pixel_regions(mask: np.ndarray) -> list[tuple[int, int, int, int, list]]:
    """Groupes de pixels voisins (8 directions) : (ligne min, ligne max, colonne min, colonne max, pixels)."""
    left = {(int(r), int(c)) for r, c in np.argwhere(mask)}
    out = []
    while left:
        stack = [left.pop()]
        px = []
        while stack:
            r, c = stack.pop()
            px.append((r, c))
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    n = (r + dr, c + dc)
                    if n in left:
                        left.remove(n)
                        stack.append(n)
        rs, cs = [p[0] for p in px], [p[1] for p in px]
        out.append((min(rs), max(rs), min(cs), max(cs), px))
    return sorted(out, key=lambda g: g[:4])


def region_box(g, h: int, w: int) -> list[float]:
    """Boîte normalisée [x0, y0, x1, y1] (0..1, origine en haut à gauche) d'un groupe de pixels."""
    return [round(g[2] / w, 4), round(g[0] / h, 4), round((g[3] + 1) / w, 4), round((g[1] + 1) / h, 4)]


def hotspot_boxes(img: np.ndarray, min_c: float = 90.0) -> list[dict]:
    """Boîtes des points chauds, si find_hotspot en voit un : une par groupe de pixels au-dessus de min_c (et non du fond :
    quand le feu remplit l'image, le fond est le feu), avec température maximale et confiance."""
    hs = find_hotspot(img, min_c=min_c)
    if hs is None:
        return []
    h, w = img.shape
    out = []
    for g in pixel_regions(img > min_c):
        temp = max(float(img[p]) for p in g[4])
        conf = min(0.99, 0.6 + (temp - min_c) / 300.0 + 0.05 * len(g[4]))
        out.append({"cls": "feu", "conf": round(conf, 2), "box": region_box(g, h, w), "temp_c": round(temp)})
    return out


def pixel_direction(col: float, row: float, w: int, h: int, fov_x_deg: float, fov_y_deg: float,
                    heading_deg: float, pitch_deg: float) -> tuple[float, float, float]:
    """Direction (Est, Nord, Haut) du centre d'un pixel. Cap aéronautique (0 = Nord, sens horaire),
    inclinaison de la caméra négative vers le bas (-90 = verticale)."""
    u = (col + 0.5) / w - 0.5
    v = 0.5 - (row + 0.5) / h
    tx, ty = math.tan(u * math.radians(fov_x_deg)), math.tan(v * math.radians(fov_y_deg))
    hd, p = math.radians(heading_deg), math.radians(pitch_deg)
    fwd = (math.sin(hd) * math.cos(p), math.cos(hd) * math.cos(p), math.sin(p))
    right = (math.cos(hd), -math.sin(hd), 0.0)
    up = (-math.sin(hd) * math.sin(p), -math.cos(hd) * math.sin(p), math.cos(p))
    d = [fwd[k] + tx * right[k] + ty * up[k] for k in range(3)]
    n = math.sqrt(sum(c * c for c in d))
    return d[0] / n, d[1] / n, d[2] / n


def geolocate(lat: float, lon: float, height_agl: float, heading_deg: float, pitch_deg: float,
              col: float, row: float, w: int = 32, h: int = 24, fov_x_deg: float = 55.0, fov_y_deg: float = 35.0):
    """Position au sol (lat, lon, distance horizontale) d'un pixel, sol plat ; None si le pixel vise le ciel."""
    e, n, u = pixel_direction(col, row, w, h, fov_x_deg, fov_y_deg, heading_deg, pitch_deg)
    if u > -0.02 or height_agl <= 0:
        return None
    t = height_agl / -u
    de, dn = e * t, n * t
    m_lon = EARTH_M_PER_DEG_LAT * math.cos(math.radians(lat))
    return lat + dn / EARTH_M_PER_DEG_LAT, lon + de / m_lon, math.hypot(de, dn)
