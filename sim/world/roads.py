"""Réseau routier réel (OpenStreetMap du paquet monde) : graphe, itinéraires, positions sur la route.

Nœuds : sommets des voies OSM (les voies qui se croisent partagent leurs sommets). Arêtes : segments
des voies carrossables, avec la classe de la voie (principale, secondaire, tertiaire, urbaine, piste)
et donc une vitesse selon le véhicule. Itinéraire : plus court en TEMPS (Dijkstra), en évitant les
segments dont une extrémité est en feu. Les composantes non reliées entre elles sont repérées pour
ne viser que des points atteignables.
"""
from __future__ import annotations

import heapq
import json
import math

import numpy as np

from .fire import BURNING

DRIVABLE = ("principale", "secondaire", "tertiaire", "urbaine", "piste")


class Roads:
    def __init__(self, world):
        self.world = world
        gj = json.loads((world.dir / "osm" / "routes.geojson").read_text(encoding="utf-8"))
        index: dict[tuple[float, float], int] = {}
        xs, zs = [], []
        self.adj: list[list[tuple[int, float, str]]] = []

        def node(lon: float, lat: float) -> int:
            k = (round(lon, 6), round(lat, 6))
            i = index.get(k)
            if i is None:
                i = len(xs)
                index[k] = i
                x, z = world.frame.to_xz(lat, lon)
                xs.append(x)
                zs.append(z)
                self.adj.append([])
            return i

        for f in gj["features"]:
            cls = f["properties"].get("classe")
            if cls not in DRIVABLE:
                continue
            g = f["geometry"]
            lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
            for line in lines:
                prev = None
                for lon, lat in line:
                    i = node(lon, lat)
                    if prev is not None and prev != i:
                        d = math.hypot(xs[i] - xs[prev], zs[i] - zs[prev])
                        self.adj[prev].append((i, d, cls))
                        self.adj[i].append((prev, d, cls))
                    prev = i
        self.x = np.array(xs)
        self.z = np.array(zs)
        self.comp = self._components()

    def _components(self) -> np.ndarray:
        comp = np.full(len(self.x), -1, np.int32)
        c = 0
        for s in range(len(self.x)):
            if comp[s] >= 0:
                continue
            stack = [s]
            comp[s] = c
            while stack:
                u = stack.pop()
                for v, _, _ in self.adj[u]:
                    if comp[v] < 0:
                        comp[v] = c
                        stack.append(v)
            c += 1
        return comp

    def nearest(self, x: float, z: float, component: int | None = None, max_d: float = 1e9) -> int | None:
        d = np.hypot(self.x - x, self.z - z)
        if component is not None:
            d = np.where(self.comp == component, d, np.inf)
        i = int(np.argmin(d))
        return i if d[i] <= max_d else None

    def pos(self, i: int) -> tuple[float, float]:
        return float(self.x[i]), float(self.z[i])

    def _burning(self, i: int) -> bool:
        r, c = self.world.rc(self.x[i], self.z[i])
        return self.world.inside(r, c) and self.fire_state[r, c] == BURNING

    fire_state = None          # renseigné par la simulation (état du feu, pour éviter les zones en feu)

    def route(self, a: int, b: int, speeds: dict[str, float]) -> tuple[list[int], float] | None:
        """Itinéraire le plus rapide de a à b : (nœuds, durée en s), ou None si inaccessible."""
        if a == b:
            return [a], 0.0
        best = {a: 0.0}
        prev: dict[int, int] = {}
        heap = [(0.0, a)]
        while heap:
            t, u = heapq.heappop(heap)
            if u == b:
                break
            if t > best.get(u, math.inf):
                continue
            for v, d, cls in self.adj[u]:
                if self.fire_state is not None and self._burning(v) and v != b:
                    continue
                nt = t + d / speeds.get(cls, 5.0)
                if nt < best.get(v, math.inf):
                    best[v] = nt
                    prev[v] = u
                    heapq.heappush(heap, (nt, v))
        if b not in best:
            return None
        path = [b]
        while path[-1] != a:
            path.append(prev[path[-1]])
        return path[::-1], best[b]

    def times_from(self, a: int, speeds: dict[str, float], limit_s: float = math.inf) -> dict[int, float]:
        """Durée de trajet (s) de a vers tous les nœuds atteignables en moins de limit_s, en évitant le feu."""
        best = {a: 0.0}
        heap = [(0.0, a)]
        while heap:
            t, u = heapq.heappop(heap)
            if t > best.get(u, math.inf) or t > limit_s:
                continue
            for v, d, cls in self.adj[u]:
                if self.fire_state is not None and self._burning(v):
                    continue
                nt = t + d / speeds.get(cls, 5.0)
                if nt < best.get(v, math.inf):
                    best[v] = nt
                    heapq.heappush(heap, (nt, v))
        return best

    def segment_class(self, a: int, b: int) -> str:
        for v, _, cls in self.adj[a]:
            if v == b:
                return cls
        return "piste"
