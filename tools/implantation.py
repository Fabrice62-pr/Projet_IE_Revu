"""Implantation des postes de Largueurs et de la caserne, à partir de la carte du risque de départ de feu.

    python tools/implantation.py ifrane                 (affiche l'analyse)
    python tools/implantation.py ifrane --write         (écrit les lieux dans zone.json et places.json)

Zone surveillée : forêt à moins de --rayon km de la base drones, plus la zone des départs de feu de la
simulation (random_ignition_max_km autour d'Ifrane). Risque : sim/world/risk.py (hypothèse : pression humaine x
combustible).

Postes de Largueurs : petits abris automatiques au bord d'une route ou d'une piste (entretien, rechargement des
boules par les gardes), hors ville. Chaque poste couvre la forêt à moins de --portee km (rayon d'action réel d'un
Largueur chargé, en été, avec 2 min 30 sur zone). Choix glouton : à chaque étape, le site qui couvre le plus de
risque encore non couvert (la base drones, qui a déjà ses Largueurs, est comptée comme couverte).

Caserne : sur une voie carrossable dans Ifrane ; minimise le temps de route moyen (pondéré par le risque) d'un
camion-citerne jusqu'aux accès routiers des zones à risque (Dijkstra sur le réseau OSM, vitesses « lourd »).
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sim.ground import KMH, SPEEDS  # noqa: E402
from sim.world.risk import road_mask, smooth, urban_mask  # noqa: E402
from sim.world.roads import Roads  # noqa: E402
from sim.world.worldpack import World  # noqa: E402

DRIVABLE = {"principale", "secondaire", "tertiaire", "urbaine", "piste"}


def disk(cells: int) -> np.ndarray:
    y, x = np.mgrid[-cells:cells + 1, -cells:cells + 1]
    return (np.hypot(x, y) <= cells).astype(np.float32)


def convolve(a: np.ndarray, ker: np.ndarray) -> np.ndarray:
    k = ker.shape[0] // 2
    H, W = a.shape[0] + 2 * k, a.shape[1] + 2 * k
    sh = (int(2 ** math.ceil(math.log2(H))), int(2 ** math.ceil(math.log2(W))))
    out = np.fft.irfft2(np.fft.rfft2(a, sh) * np.fft.rfft2(ker, sh), sh)
    return out[k:k + a.shape[0], k:k + a.shape[1]]


def dijkstra_all(roads: Roads, src: int, speeds: dict) -> np.ndarray:
    dist = np.full(len(roads.x), np.inf)
    dist[src] = 0.0
    heap = [(0.0, src)]
    while heap:
        t, u = heapq.heappop(heap)
        if t > dist[u]:
            continue
        for v, d, cls in roads.adj[u]:
            nt = t + d / speeds.get(cls, 5.0)
            if nt < dist[v]:
                dist[v] = nt
                heapq.heappush(heap, (nt, v))
    return dist


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("zone")
    ap.add_argument("--rayon", type=float, default=8.5, help="zone surveillée autour de la base drones (km)")
    ap.add_argument("--portee", type=float, default=1.2, help="rayon couvert par un poste de Largueurs (km)")
    ap.add_argument("--postes", type=int, default=6, help="nombre de postes à écrire")
    ap.add_argument("--max-postes", type=int, default=12, help="longueur de la courbe de couverture")
    ap.add_argument("--caserne-zone", choices=("ville", "libre"), default="ville",
                    help="ville : dans le tissu urbain d'Ifrane ; libre : sur une route à moins de 8 km d'Ifrane")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    w = World(args.zone)
    cfg = json.loads((ROOT / "data" / "sim" / "config.json").read_text(encoding="utf-8"))
    ign_km = float(cfg.get("fire", {}).get("random_ignition_max_km", 7))
    rows, cols = np.mgrid[0:w.rows, 0:w.cols]
    xs, zs = w.x0 + (cols + 0.5) * w.cell, w.z0 + (rows + 0.5) * w.cell
    base = w.place("base_drones")
    bx, bz = w.frame.to_xz(base["lat"], base["lon"])
    zone = (w.fuel >= 4) & ((np.hypot(xs - bx, zs - bz) <= args.rayon * 1000) | (np.hypot(xs, zs) <= ign_km * 1000))
    risk = np.where(zone, w.risk, 0.0).astype(np.float64)
    total = risk.sum()
    urban = urban_mask(w)
    print(f"Zone surveillée : {zone.sum() * w.cell ** 2 / 1e6:.0f} km² de forêt "
          f"({w.risk[zone].sum() * 100:.0f} % du risque de tout le paquet monde)")

    # ------------------------------------------------------------------ postes de Largueurs
    R = int(round(args.portee * 1000 / w.cell))
    ker = disk(R)
    near_road = smooth(road_mask(w, DRIVABLE), w.cell, 30.0) > 0.3          # ~ à moins de 60 m d'une voie
    cand = near_road & (urban < 0.5) & ~np.isin(w.landcover, (80,)) & (np.hypot(xs - bx, zs - bz) > 1500)
    cand &= ((rows % 3) == 0) & ((cols % 3) == 0)                            # pas de 90 m
    rem = risk.copy()
    rem[np.hypot(xs - bx, zs - bz) <= args.portee * 1000] = 0.0             # déjà couvert par la base drones
    base_cov = 1 - rem.sum() / total
    print(f"\nCouverture par les Largueurs de la base drones seule : {base_cov * 100:.1f} % du risque "
          f"(rayon {args.portee:.1f} km)")
    posts, curve = [], []
    for k in range(args.max_postes):
        cov = convolve(rem, ker)
        cov[~cand] = -1
        i = int(np.argmax(cov))
        r, c = divmod(i, w.cols)
        if cov[r, c] <= 0:
            break
        x, z = w.cell_center(r, c)
        gain = float(cov[r, c]) / total
        rem[np.hypot(xs - x, zs - z) <= args.portee * 1000] = 0.0
        covered = 1 - rem.sum() / total
        lat, lon = w.frame.to_latlon(x, z)
        posts.append({"x": x, "z": z, "lat": lat, "lon": lon, "gain": gain, "cumul": covered, "alt": float(w.dem[r, c])})
        curve.append(covered)
    print(f"{'postes':>6} {'gain':>7} {'couvert':>8}  position")
    for k, p in enumerate(posts, 1):
        print(f"{k:>6} {p['gain'] * 100:6.1f} % {p['cumul'] * 100:7.1f} %  {p['lat']:.5f}, {p['lon']:.5f}  ({p['alt']:.0f} m)")

    # ------------------------------------------------------------------ caserne
    roads = Roads(w)
    main = int(np.bincount(roads.comp).argmax())
    speeds = {k: v * KMH for k, v in SPEEDS["lourd"].items()}
    rng = np.random.default_rng(0)
    fr = np.flatnonzero(risk.ravel() > 0)
    pr = risk.ravel()[fr] / risk.ravel()[fr].sum()
    pick = rng.choice(fr, size=500, p=pr)
    good = np.flatnonzero(roads.comp == main)
    demand = []
    for i in pick:
        r, c = divmod(int(i), w.cols)
        x, z = w.cell_center(r, c)
        demand.append(int(good[np.argmin(np.hypot(roads.x[good] - x, roads.z[good] - z))]))
    demand = np.array(demand)
    # candidats : nœuds de la composante principale, dans le tissu urbain d'Ifrane, sur une voie carrossable
    rr, cc = ((roads.z - w.z0) // w.cell).astype(int), ((roads.x - w.x0) // w.cell).astype(int)
    inside = (rr >= 0) & (rr < w.rows) & (cc >= 0) & (cc < w.cols)
    u = np.zeros(len(roads.x))
    u[inside] = urban[rr[inside], cc[inside]]
    drivable = np.array([any(cls in DRIVABLE for _, _, cls in roads.adj[i]) for i in range(len(roads.x))])
    if args.caserne_zone == "ville":
        town, spacing = (roads.comp == main) & (u > 0.5) & (np.hypot(roads.x, roads.z) < 3000) & drivable, 150
    else:
        axes = np.array([any(cls in ("principale", "secondaire", "tertiaire") for _, _, cls in roads.adj[i])
                         for i in range(len(roads.x))])
        town, spacing = (roads.comp == main) & axes & (np.hypot(roads.x, roads.z) < 8000), 400
    cands, taken = [], []
    for i in np.flatnonzero(town)[np.argsort(np.hypot(roads.x, roads.z)[town])]:
        if all(math.hypot(roads.x[i] - roads.x[j], roads.z[i] - roads.z[j]) > spacing for j in taken):
            taken.append(i)
            cands.append(int(i))
    prov = w.place("caserne")
    px, pz = w.frame.to_xz(prov["lat"], prov["lon"])
    prov_node = roads.nearest(px, pz, main)
    print(f"\nCaserne ({args.caserne_zone}) : {len(cands)} sites candidats, 500 points de demande tirés selon le risque")
    res = []
    for i in cands + [prov_node]:
        d = dijkstra_all(roads, i, speeds)[demand]
        res.append({"node": i, "moy_min": float(np.mean(d)) / 60, "p90_min": float(np.percentile(d, 90)) / 60})
    prov_res = res.pop()
    res.sort(key=lambda r: r["moy_min"])
    print(f"{'rang':>4} {'moyenne':>8} {'90e c.':>7}  position")
    for k, r in enumerate(res[:5], 1):
        lat, lon = w.frame.to_latlon(*roads.pos(r["node"]))
        print(f"{k:>4} {r['moy_min']:6.1f} min {r['p90_min']:5.1f} min  {lat:.5f}, {lon:.5f}")
    print(f"position provisoire (centre-ville) : {prov_res['moy_min']:.1f} min, 90e centile {prov_res['p90_min']:.1f} min")
    best = res[0]
    blat, blon = w.frame.to_latlon(*roads.pos(best["node"]))

    if not args.write:
        return
    n = min(args.postes, len(posts))
    note_post = ("Placé par tools/implantation.py (couverture gloutonne du risque de départ de feu, rayon "
                 f"{args.portee:.1f} km) : abri automatique au bord d'une voie, un Largueur, recharge sur place.")
    entries = [{"id": f"poste_largueur_{k}", "nom": f"Poste Largueurs {k}", "type": "drone_post",
                "lat": round(p["lat"], 6), "lon": round(p["lon"], 6), "portee_m": round(args.portee * 1000),
                "note": note_post + f" Gain {p['gain'] * 100:.1f} % du risque, cumul {p['cumul'] * 100:.1f} %."}
               for k, p in enumerate(posts[:n], 1)]
    note_cas = (f"Position stratégique calculée par tools/implantation.py (position réelle inconnue) : temps de route moyen "
                f"{best['moy_min']:.1f} min vers les zones à risque (90e centile {best['p90_min']:.1f} min), contre "
                f"{prov_res['moy_min']:.1f} min au centre-ville. À remplacer par la position réelle.")
    zp = w.dir / "zone.json"
    zj = json.loads(zp.read_text(encoding="utf-8"))
    zj["lieux"] = [p for p in zj["lieux"] if p.get("type") != "drone_post"]
    for p in zj["lieux"]:
        if p["id"] == "caserne":
            p.update(lat=round(blat, 6), lon=round(blon, 6), note=note_cas, a_verifier=True)
            p.pop("pres_de", None)
    zj["lieux"] += entries
    zp.write_text(json.dumps(zj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pp = w.dir / "places.json"
    pj = json.loads(pp.read_text(encoding="utf-8"))
    pj["lieux"] = [p for p in pj["lieux"] if p.get("type") != "drone_post"]
    for p in pj["lieux"]:
        if p["id"] == "caserne":
            p.update(lat=round(blat, 6), lon=round(blon, 6), source="calcul", a_verifier=True,
                     alt=round(w.height_at(*roads.pos(best["node"])), 1))
    for e in entries:
        x, z = w.frame.to_xz(e["lat"], e["lon"])
        pj["lieux"].append({"id": e["id"], "nom": e["nom"], "type": "drone_post", "lat": e["lat"], "lon": e["lon"],
                            "source": "calcul", "alt": round(w.height_at(x, z), 1), "a_verifier": False,
                            "portee_m": e["portee_m"]})
    pp.write_text(json.dumps(pj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{n} postes et la caserne écrits dans {zp.relative_to(ROOT)} et {pp.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
