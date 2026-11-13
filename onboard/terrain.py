"""Modèle de terrain embarqué : altitude du sol (paquet monde, Copernicus 30 m) et géolocalisation d'un pixel
par lancer de rayon sur le relief (au lieu d'un sol plat).

À copier sur le drone : data/world/<zone>/grids.npz (2 Mo) et data/world/<zone>/meta.json.
    python -m onboard ... --terrain data/world/ifrane
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .detection import EARTH_M_PER_DEG_LAT, pixel_direction


class Terrain:
    def __init__(self, folder: str | Path):
        folder = Path(folder)
        g = json.loads((folder / "meta.json").read_text(encoding="utf-8"))["grille"]
        self.dem = np.load(folder / "grids.npz")["dem"].astype(np.float32)
        self.nord, self.ouest = g["nord"], g["ouest"]
        self.dlat, self.dlon = g["dlat"], g["dlon"]
        self.rows, self.cols = self.dem.shape

    def height(self, lat: float, lon: float) -> float | None:
        """Altitude du sol (m, bilinéaire), None hors de la zone."""
        fr = (self.nord - lat) / self.dlat - 0.5
        fc = (lon - self.ouest) / self.dlon - 0.5
        if not (0 <= fr < self.rows - 1 and 0 <= fc < self.cols - 1):
            return None
        r0, c0 = int(fr), int(fc)
        tr, tc = fr - r0, fc - c0
        d = self.dem
        top = d[r0, c0] * (1 - tc) + d[r0, c0 + 1] * tc
        bot = d[r0 + 1, c0] * (1 - tc) + d[r0 + 1, c0 + 1] * tc
        return float(top * (1 - tr) + bot * tr)

    def geolocate(self, lat: float, lon: float, alt_amsl: float, heading_deg: float, pitch_deg: float,
                  col: float, row: float, w: int = 32, h: int = 24, fov_x_deg: float = 55.0, fov_y_deg: float = 35.0,
                  step_m: float = 10.0, max_m: float = 4000.0):
        """Point où le rayon du pixel touche le relief : (lat, lon, distance horizontale, altitude du sol) ou None."""
        e, n, u = pixel_direction(col, row, w, h, fov_x_deg, fov_y_deg, heading_deg, pitch_deg)
        if u > -0.005:
            return None
        m_lon = EARTH_M_PER_DEG_LAT * math.cos(math.radians(lat))
        prev = None
        t = 0.0
        while t <= max_m:
            plat, plon = lat + n * t / EARTH_M_PER_DEG_LAT, lon + e * t / m_lon
            g = self.height(plat, plon)
            if g is None:
                return None
            above = alt_amsl + u * t - g
            if above <= 0:
                if prev is not None:                  # interpolation entre les deux derniers pas
                    t0, a0 = prev
                    t = t0 + (t - t0) * a0 / max(a0 - above, 1e-6)
                plat, plon = lat + n * t / EARTH_M_PER_DEG_LAT, lon + e * t / m_lon
                return plat, plon, math.hypot(e * t, n * t), self.height(plat, plon)
            prev = (t, above)
            t += step_m
        return None
