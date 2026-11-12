"""Repère local métrique <-> coordonnées géographiques (WGS84).

Projection équirectangulaire locale : x = (lon - lon0) * m_lon, z = (lat0 - lat) * m_lat, avec les
mètres par degré calculés au centre de la grille (tools/build_worldpack.py). Les cellules de la
grille sont alors des carrés exacts dans ce repère ; sur ~25 km l'écart avec les distances
géodésiques reste sous 0,3 %.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class LocalFrame:
    lat0: float
    lon0: float
    m_lat: float      # mètres par degré de latitude
    m_lon: float      # mètres par degré de longitude

    def to_xz(self, lat: float, lon: float) -> tuple[float, float]:
        return (lon - self.lon0) * self.m_lon, (self.lat0 - lat) * self.m_lat

    def to_latlon(self, x: float, z: float) -> tuple[float, float]:
        return self.lat0 - z / self.m_lat, self.lon0 + x / self.m_lon

    def as_dict(self) -> dict:
        return {"lat0": self.lat0, "lon0": self.lon0, "m_par_deg_lat": self.m_lat, "m_par_deg_lon": self.m_lon,
                "repere": "x vers l'Est, z vers le Sud (m) ; lat = lat0 - z/m_lat ; lon = lon0 + x/m_lon"}


def heading_deg(dx: float, dz: float) -> float:
    """Cap dans la convention du poste de commandement : 0 = Est, 90 = Sud (sens horaire)."""
    return math.degrees(math.atan2(dz, dx)) % 360.0
