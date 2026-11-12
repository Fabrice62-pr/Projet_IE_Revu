"""Choix d'un emplacement stratégique pour la base drones d'une zone.

    python tools/choose_drone_base.py ifrane            (affiche le classement)
    python tools/choose_drone_base.py ifrane --write    (écrit le meilleur site dans zone.json)

Critères (score pondéré) :
  - couverture : part de la forêt à moins de `rayon` km visible en ligne directe depuis le mât de
    la station sol (portée radio et appui visuel), pour un drone à 60 m au-dessus du sol ;
  - centralité : distance moyenne aux cellules de forêt (temps de transit, autonomie) ;
  - accès : à moins de 250 m d'une route ou d'une piste carrossable (ravitaillement, batteries) ;
  - sécurité : à plus de 3 km de l'aérodrome, hors ville, sur un terrain non boisé (décollage).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sim.world.terrain import viewshed_fraction  # noqa: E402
from sim.world.worldpack import World  # noqa: E402

DRIVABLE = {"principale", "secondaire", "tertiaire", "urbaine", "piste"}


def road_mask(world: World) -> np.ndarray:
    """Cellules traversées par une route ou une piste carrossable."""
    m = np.zeros((world.rows, world.cols), bool)
    gj = json.loads((world.dir / "osm" / "routes.geojson").read_text(encoding="utf-8"))
    for f in gj["features"]:
        if f["properties"].get("classe") not in DRIVABLE:
            continue
        geom = f["geometry"]
        lines = [geom["coordinates"]] if geom["type"] == "LineString" else geom["coordinates"]
        for line in lines:
            for (lo1, la1), (lo2, la2) in zip(line, line[1:]):
                x1, z1 = world.frame.to_xz(la1, lo1)
                x2, z2 = world.frame.to_xz(la2, lo2)
                n = max(1, int(math.hypot(x2 - x1, z2 - z1) / (world.cell / 2)))
                for t in np.linspace(0, 1, n + 1):
                    r, c = world.rc(x1 + (x2 - x1) * t, z1 + (z2 - z1) * t)
                    if world.inside(r, c):
                        m[r, c] = True
    return m


def dilate(m: np.ndarray, k: int) -> np.ndarray:
    out = m.copy()
    for _ in range(k):
        p = np.pad(out, 1)
        out = out | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("zone")
    ap.add_argument("--rayon", type=float, default=8.0, help="rayon d'évaluation (km)")
    ap.add_argument("--mat", type=float, default=10.0, help="hauteur du mât de la station sol (m)")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    w = World(args.zone)
    forest = w.fuel >= 4
    roads = dilate(road_mask(w), int(250 / w.cell))
    lc = np.load(w.dir / "grids.npz")["landcover"]
    open_ground = ~np.isin(lc, (10, 50, 80))          # ni arbres, ni bâti, ni eau

    rows, cols = np.mgrid[0:w.rows, 0:w.cols]
    xs, zs = w.x0 + (cols + 0.5) * w.cell, w.z0 + (rows + 0.5) * w.cell
    aero = w.place("aerodrome")
    ax, az = w.frame.to_xz(aero["lat"], aero["lon"]) if aero else (1e9, 1e9)
    far_aero = np.hypot(xs - ax, zs - az) > 3000
    far_town = np.hypot(xs, zs) > 1500
    inner = (np.abs(xs) < 7000) & (np.abs(zs) < 7000)     # rester au cœur de la zone

    ok = roads & open_ground & far_aero & far_town & inner
    # pré-sélection : points hauts (éminences locales) parmi les sites admissibles
    rr, cc = np.nonzero(ok)
    order = np.argsort(-w.dem[rr, cc])
    cand, taken = [], []
    for i in order:
        r, c = int(rr[i]), int(cc[i])
        if all(abs(r - r2) + abs(c - c2) > 40 for r2, c2 in taken):
            taken.append((r, c))
            cand.append((r, c))
        if len(cand) >= 40:
            break

    fr, fc = np.nonzero(forest)
    fx, fz = w.x0 + (fc + 0.5) * w.cell, w.z0 + (fr + 0.5) * w.cell
    results = []
    print(f"{len(cand)} sites candidats (points hauts, accès routier, hors ville et aérodrome)")
    for r, c in cand:
        x, z = w.cell_center(r, c)
        cov = viewshed_fraction(w, x, z, args.mat, 60.0, args.rayon * 1000, mask=forest, n_rays=120)
        dmean = float(np.mean(np.hypot(fx - x, fz - z))) / 1000
        score = cov - 0.04 * dmean
        lat, lon = w.frame.to_latlon(x, z)
        results.append({"score": score, "couverture": cov, "dist_moy_km": dmean, "lat": lat, "lon": lon,
                        "alt": float(w.dem[r, c]), "x": x, "z": z})
    results.sort(key=lambda d: -d["score"])
    print(f"{'rang':>4} {'score':>6} {'forêt visible':>13} {'dist. moy.':>10} {'altitude':>8}  position")
    for i, d in enumerate(results[:8], 1):
        print(f"{i:>4} {d['score']:6.3f} {d['couverture'] * 100:12.1f} % {d['dist_moy_km']:8.1f} km "
              f"{d['alt']:7.0f} m  {d['lat']:.5f}, {d['lon']:.5f}")
    best = results[0]
    if args.write:
        zp = w.dir / "zone.json"
        zone = json.loads(zp.read_text(encoding="utf-8"))
        for p in zone["lieux"]:
            if p["id"] == "base_drones":
                p["lat"], p["lon"] = round(best["lat"], 6), round(best["lon"], 6)
                p.pop("pres_de", None)
                p["note"] = (f"Choisie par tools/choose_drone_base.py : {best['couverture'] * 100:.0f} % de la forêt "
                             f"à moins de {args.rayon:.0f} km en vue directe (mât {args.mat:.0f} m, drone à 60 m), "
                             f"altitude {best['alt']:.0f} m, accès routier. Modifiable.")
        zp.write_text(json.dumps(zone, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Base drones écrite dans {zp.relative_to(ROOT)} ; relancer tools/build_worldpack.py {args.zone}")


if __name__ == "__main__":
    main()
