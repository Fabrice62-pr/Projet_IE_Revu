"""Sources chaudes qui ne sont pas un feu de forêt : feux de camp, barbecues, bivouacs (les braises des cellules brûlées
sont dans sim/drones/sensors.py). Elles trompent le seuil thermique comme sur le terrain : un feu de camp de 1 m² à 800 °C
suffit à faire dépasser 90 °C à un pixel de 3 m de côté.

Réglages : section « sources_chaudes » de data/sim/config.json. Tirages aléatoires propres (le feu et la flotte n'en
dépendent pas). Une source n'allume jamais la forêt : les départs de feu restent ceux du scénario.
"""
from __future__ import annotations

import math

import numpy as np

# genre : (surface m², température K)
KINDS = {"feu_de_camp": (1.0, 1073.0), "barbecue": (0.3, 973.0), "bivouac": (0.8, 1073.0)}
SITES = {"camp_site": (("feu_de_camp", (19.0, 24.0), 0.7), ("barbecue", (12.0, 15.0), 0.5), ("barbecue", (19.0, 22.0), 0.5)),
         "picnic_site": (("barbecue", (12.0, 15.0), 0.6), ("barbecue", (18.0, 21.0), 0.4)),
         "park": (("barbecue", (12.0, 15.0), 0.4),)}


class HotSources:
    def __init__(self, world, cfg: dict, seed: int, center: tuple[float, float]):
        self.world = world
        self.on = bool(cfg.get("actif", False))
        self.rate = float(cfg.get("bivouacs_par_heure", 0.5))
        self.radius = float(cfg.get("bivouacs_rayon_km", 8)) * 1000.0
        self.center = center
        self.rng = np.random.default_rng([seed, 9])
        self.list: list[dict] = []
        self.array = np.zeros((0, 4))                # x, z, surface, température (K)
        self.sites = [(s["type"], *world.frame.to_xz(s["lat"], s["lon"])) for s in world.places.get("sites_visiteurs", [])
                      if s["type"] in SITES] if self.on else []
        self._hour = None
        self._acc = 1e9
        self._n = 0

    def _add(self, kind: str, x: float, z: float, end: float) -> None:
        self._n += 1
        self.list.append({"id": f"H{self._n}", "kind": kind, "x": x, "z": z, "end": end})

    def step(self, dt: float, t: float, hour: float) -> None:
        if not self.on:
            return
        self._acc += dt
        if self._acc < 30.0:
            return
        el, self._acc = min(self._acc, 30.0), 0.0
        self.list = [s for s in self.list if s["end"] > t]
        if int(hour) != self._hour:                  # nouvelle heure : qui allume quoi sur les sites de loisirs
            self._hour = int(hour)
            for kind_site, x, z in self.sites:
                for kind, (h0, h1), p in SITES[kind_site]:
                    if h0 <= int(hour) < h1 and self.rng.random() < p:
                        a, r = self.rng.uniform(0, 2 * math.pi), self.rng.uniform(5, 35)
                        self._add(kind, x + math.cos(a) * r, z + math.sin(a) * r, t + 3600.0)
        if self.rng.random() < self.rate * el / 3600.0:
            w = self.world
            for _ in range(60):
                a, r = self.rng.uniform(0, 2 * math.pi), self.radius * math.sqrt(self.rng.random())
                x, z = self.center[0] + math.cos(a) * r, self.center[1] + math.sin(a) * r
                if w.inside(*w.rc(x, z)) and w.fuel[w.rc(x, z)] >= 3:
                    self._add("bivouac", x, z, t + float(self.rng.uniform(2400, 7200)))
                    break
        self.array = np.array([(s["x"], s["z"], *KINDS[s["kind"]]) for s in self.list]).reshape(-1, 4)

    def near(self, x: float, z: float, radius: float) -> dict | None:
        d = [(math.hypot(s["x"] - x, s["z"] - z), k) for k, s in enumerate(self.list)]
        best = min(d, default=None)
        return self.list[best[1]] if best and best[0] <= radius else None
