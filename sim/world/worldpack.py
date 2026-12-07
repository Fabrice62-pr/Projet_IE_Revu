"""Chargement d'un paquet monde (data/world/<zone>/, construit par tools/build_worldpack.py)."""
from __future__ import annotations

import json
import math
from functools import cached_property
from pathlib import Path

import numpy as np

from ..geo import LocalFrame

ROOT = Path(__file__).resolve().parents[2]

# lieux du paquet monde -> types de lieux connus du poste de commandement (map.js)
PLACE_KIND = {
    "drone_base": "base", "fire_station": "fire_station", "hospital": "hospital", "police": "police",
    "ranger_station": "rangers", "sawmill": "sawmill", "aerodrome": "aerodrome",
}


class World:
    def __init__(self, zone: str):
        self.zone = zone
        self.dir = ROOT / "data" / "world" / zone
        if not (self.dir / "meta.json").exists():
            raise FileNotFoundError(f"paquet monde absent : {self.dir} (python tools/build_worldpack.py {zone})")
        self.meta = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
        self.places = json.loads((self.dir / "places.json").read_text(encoding="utf-8"))
        grids = np.load(self.dir / "grids.npz")
        self.dem: np.ndarray = grids["dem"].astype(np.float32)          # (lignes, colonnes), ligne 0 au nord
        self.fuel: np.ndarray = grids["fuel"].astype(np.uint8)
        self.treecover: np.ndarray = grids["treecover"].astype(np.uint8)
        self.landcover: np.ndarray = grids["landcover"].astype(np.uint8)   # classes ESA WorldCover
        self.dem_min = float(self.dem.min())

        g = self.meta["grille"]
        self.rows, self.cols = int(g["lignes"]), int(g["colonnes"])
        self.cell = float(g["cellule_m"])
        o = self.places["origine"]
        self.frame = LocalFrame(o["lat"], o["lon"], g["m_par_deg_lat"], g["m_par_deg_lon"])
        # coin nord-ouest de la grille dans le repère local
        self.x0, self.z0 = self.frame.to_xz(g["nord"], g["ouest"])
        self.x1 = self.x0 + self.cols * self.cell
        self.z1 = self.z0 + self.rows * self.cell

    # ------------------------------------------------------------- grille
    def rc(self, x: float, z: float) -> tuple[int, int]:
        return int((z - self.z0) // self.cell), int((x - self.x0) // self.cell)

    def inside(self, r: int, c: int) -> bool:
        return 0 <= r < self.rows and 0 <= c < self.cols

    def cell_center(self, r: int, c: int) -> tuple[float, float]:
        return self.x0 + (c + 0.5) * self.cell, self.z0 + (r + 0.5) * self.cell

    def height_at(self, x: float, z: float) -> float:
        """Altitude du sol (m), interpolation bilinéaire."""
        fx = (x - self.x0) / self.cell - 0.5
        fz = (z - self.z0) / self.cell - 0.5
        c0 = min(max(int(math.floor(fx)), 0), self.cols - 2)
        r0 = min(max(int(math.floor(fz)), 0), self.rows - 2)
        tx = min(max(fx - c0, 0.0), 1.0)
        tz = min(max(fz - r0, 0.0), 1.0)
        d = self.dem
        top = d[r0, c0] * (1 - tx) + d[r0, c0 + 1] * tx
        bot = d[r0 + 1, c0] * (1 - tx) + d[r0 + 1, c0 + 1] * tx
        return float(top * (1 - tz) + bot * tz)

    @cached_property
    def risk(self) -> np.ndarray:
        """Risque relatif de départ de feu par cellule (sim/world/risk.py ; somme 1 sur la forêt)."""
        from .risk import risk_map
        return risk_map(self)[0]

    @cached_property
    def urban(self) -> np.ndarray:
        """Tissu urbain 0-1 par cellule (sim/world/risk.py) : la végétation enclavée dans le bâti n'est pas de la forêt."""
        from .risk import urban_mask
        return urban_mask(self)

    def place(self, pid: str) -> dict | None:
        return next((p for p in self.places["lieux"] if p["id"] == pid), None)

    # ------------------------------------------------------------- carte du poste de commandement
    def map_meta(self, seed: int) -> dict:
        f = self.frame
        places = []
        for p in self.places["lieux"]:
            if p["type"] == "drone_post":          # postes de Largueurs : seulement les actifs (Fleet.map_places)
                continue
            x, z = f.to_xz(p["lat"], p["lon"])
            e = {"kind": PLACE_KIND.get(p["type"], p["type"]), "name": p["nom"], "center": [round(x, 1), round(z, 1)]}
            if p["type"] == "drone_base":
                e["radius"] = 25
            places.append(e)
        for w in [w for w in self.places["points_eau"] if w["nom"] != "Plan d'eau"][:8]:   # lacs nommés
            x, z = f.to_xz(w["lat"], w["lon"])
            places.append({"kind": "lake", "name": w["nom"], "center": [round(x, 1), round(z, 1)]})
        api = f"/api/world/{self.zone}"
        return {
            "bounds": [round(self.x0, 1), round(self.z0, 1), round(self.x1, 1), round(self.z1, 1)],
            "seed": seed,
            "res": [self.cols, self.rows],
            "geo": {
                "zone": self.zone, "nom": self.meta["nom"], **f.as_dict(),
                "bbox": {k: self.meta["grille"][k] for k in ("sud", "ouest", "nord", "est")},
                "couches": {
                    "routes": f"{api}/osm/routes.geojson", "eau": f"{api}/osm/eau.geojson",
                    "batiments": f"{api}/osm/batiments.geojson",
                    "combustible": f"{api}/render/combustible.png", "ombrage": f"{api}/render/ombrage.png",
                    # rendus du relief (tools/render_relief.py), absents d'un paquet monde plus ancien
                    **{k: f"{api}/{v}" for k, v in self.meta["fichiers"]["rendus"].items() if k in ("pentes", "courbes", "sommets")},
                },
                "relief": self.meta.get("relief"),
                "attribution": " · ".join(s["attribution"] for s in self.meta["sources"]),
            },
            "fire_grid": {"w": self.cols, "h": self.rows, "cell": self.cell,
                          "origin": [round(self.x0, 2), round(self.z0, 2)]},
            "places": places,
        }

    def relief_png(self) -> bytes:
        return (self.dir / "render" / "relief.png").read_bytes()
