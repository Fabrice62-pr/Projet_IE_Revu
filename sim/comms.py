"""Liaisons radio LoRa (868 MHz) entre la station sol, les drones et les relais.

Bilan de liaison :  RSSI = P_tx + G_tx + G_rx - (FSPL(d) + pertes_supplémentaires + obstacle)
    FSPL(d) = 32,44 + 20 log10(f_MHz) + 20 log10(d_km)
    obstacle : perte ajoutée si le relief coupe la ligne directe (ligne de vue sur le modèle de terrain,
               courbure terrestre et réfraction radio comprises, sim/world/terrain.py)
Lien établi si RSSI ≥ sensibilité + marge. Réseau : un drone est relié s'il existe un chemin vers la
station sol, directement ou par des drones « relais » (recherche en largeur).
"""
from __future__ import annotations

import math
from collections import deque

from .world.terrain import line_of_sight


class Radio:
    def __init__(self, world, cfg: dict):
        self.world = world
        self.f_mhz = float(cfg.get("frequence_mhz", 868))
        self.p_tx = float(cfg.get("puissance_dbm", 14))
        self.g_default = float(cfg.get("gain_antenne_dbi", 2))
        self.sens = float(cfg.get("sensibilite_dbm", -129))
        self.margin = float(cfg.get("marge_db", 6))
        self.extra = float(cfg.get("pertes_supplementaires_db", 30))
        self.obstacle = float(cfg.get("perte_obstacle_db", 25))
        self.period = float(cfg.get("periode_s", 2.0))
        self._acc = self.period
        self.links: list[tuple[str, str, float]] = []      # (a, b, qualité 0..1) liens actifs
        self.connected: dict[str, bool] = {}
        self.rssi: dict[str, float] = {}                   # meilleur RSSI vers le réseau, par drone

    def link_rssi(self, a: tuple[float, float, float], b: tuple[float, float, float], ga: float, gb: float) -> float:
        d_km = max(0.001, math.dist((a[0], a[2]), (b[0], b[2])) / 1000.0)
        fspl = 32.44 + 20 * math.log10(self.f_mhz) + 20 * math.log10(d_km)
        los = line_of_sight(self.world, a[0], a[2], a[1], b[0], b[2], b[1], step=self.world.cell * 2)
        return self.p_tx + ga + gb - fspl - self.extra - (0.0 if los else self.obstacle)

    def free_rssi(self, a, b, ga: float, gb: float) -> float:
        """RSSI en vue directe (sans tester le relief) : écarte à peu de frais les paires hors de portée."""
        d_km = max(0.001, math.dist((a[0], a[2]), (b[0], b[2])) / 1000.0)
        return self.p_tx + ga + gb - (32.44 + 20 * math.log10(self.f_mhz) + 20 * math.log10(d_km)) - self.extra

    def quality(self, rssi: float) -> float:
        return max(0.0, min(1.0, (rssi - self.sens - self.margin) / 20.0))

    def step(self, dt: float, stations, nodes: list[dict]) -> bool:
        """stations : [(id, (x, y, z))] (station du PC, bases avancées) ;
        nodes : [{id, pos (x, y, z), relay (bool), gain, active (bool)}]. Retourne vrai si recalculé."""
        self._acc += dt
        if self._acc < self.period:
            return False
        self._acc = 0.0
        ok = self.sens + self.margin
        active = [n for n in nodes if n["active"]]
        self.links = []
        connected = {sid: True for sid, _ in stations}
        best: dict[str, float] = {}
        queue = deque([(sid, pos, self.g_default) for sid, pos in stations])
        while queue:                                       # recherche en largeur depuis la station sol
            src_id, src_pos, src_g = queue.popleft()
            for n in active:
                if n["id"] in connected:
                    continue
                r = self.link_rssi(src_pos, n["pos"], src_g, n["gain"])
                best[n["id"]] = max(best.get(n["id"], -999.0), r)
                if r >= ok:
                    connected[n["id"]] = True
                    self.links.append((src_id, n["id"], self.quality(r)))
                    if n["relay"]:
                        queue.append((n["id"], n["pos"], n["gain"]))
        for n in nodes:
            self.connected[n["id"]] = n["id"] in connected or not n["active"]
            if n["id"] in best:
                self.rssi[n["id"]] = round(best[n["id"]], 1)
        return True
