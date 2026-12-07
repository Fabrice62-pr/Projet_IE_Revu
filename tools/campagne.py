"""Campagne de simulations : compare des variantes de configuration sur plusieurs graines aléatoires.

    python tools/campagne.py data/campagnes/implantation_et_moyens.json [--processus 6]

Chaque (variante, graine) est une simulation complète sans affichage (feu, drones, règles, services, civils) ;
la graine change le lieu des départs de feu « random », la météo fluctuante, les braconniers, etc.
Résultat : data/bilans/campagne-<nom>-<date>.json, affiché par la page « Bilan » du poste de commandement
(http://127.0.0.1:8765/bilan).

Fichier de campagne :
{
  "nom": "...", "description": "...", "duree_min": 90, "graines": [1, 2, 3],
  "scenario": [ {"t": 600, "action": {"type": "ignite", "position": "random"}} ],
  "commun": { "weather.wind_speed": 6 },                       (modifications pour toutes les variantes)
  "variantes": [ {"nom": "Référence", "modifs": {}},
                 {"nom": "Sans base avancée", "modifs": {"services.base_avancee.vehicules": 0}} ]
}
Clés de modification : chemin dans data/sim/config.json, séparé par des points.
"""
from __future__ import annotations

import argparse
import copy
import json
import multiprocessing as mp
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def apply(cfg: dict, modifs: dict) -> dict:
    for path, value in modifs.items():
        node = cfg
        keys = path.split(".")
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value
    return cfg


def run_one(job: dict) -> dict:
    """Une simulation (exécutée dans un processus séparé)."""
    import contextlib
    import io
    from sim.engine import Simulation, load_config
    cfg = load_config()
    cfg["mavlink"] = {}
    cfg["compagnon"] = []
    cfg["scenario_events"] = copy.deepcopy(job["scenario"])
    cfg.setdefault("planification", {})["attendre_plan"] = False   # campagne : patrouilles automatiques, sans plan tracé
    apply(cfg, job["commun"])
    apply(cfg, job["modifs"])
    cfg["seed"] = job["graine"]
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):          # journal de la simulation : silencieux
        sim = Simulation(cfg)
        for _ in range(int(job["duree_min"] * 60 / sim.dt)):
            sim.step()
            sim.outbox.clear()
    rep = sim.bilan.report()
    rep.update(variante=job["variante"], calcul_s=round(time.perf_counter() - t0, 1))
    return rep


def synthese(runs: list[dict]) -> dict:
    out = {}
    for k in runs[0]["indicateurs"]:
        vals = [r["indicateurs"][k] for r in runs if r["indicateurs"][k] is not None]
        out[k] = {"mediane": round(statistics.median(vals), 2) if vals else None,
                  "min": min(vals) if vals else None, "max": max(vals) if vals else None, "n": len(vals)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("campagne", help="fichier de campagne (JSON)")
    ap.add_argument("--processus", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = ap.parse_args()
    camp = json.loads(Path(args.campagne).read_text(encoding="utf-8"))
    jobs = [{"variante": v["nom"], "modifs": v.get("modifs", {}), "graine": g, "duree_min": camp.get("duree_min", 90),
             "scenario": camp.get("scenario", []), "commun": camp.get("commun", {})}
            for v in camp["variantes"] for g in camp["graines"]]
    print(f"Campagne « {camp['nom']} » : {len(camp['variantes'])} variantes x {len(camp['graines'])} graines = "
          f"{len(jobs)} simulations de {camp.get('duree_min', 90)} min, {args.processus} processus")
    t0 = time.perf_counter()
    results = []
    with mp.Pool(args.processus) as pool:
        for i, r in enumerate(pool.imap_unordered(run_one, jobs), 1):
            results.append(r)
            ind = r["indicateurs"]
            print(f"  [{i:2d}/{len(jobs)}] {r['variante']:<28} graine {r['graine']:<4} alerte {ind['delai_alerte_min']} min, "
                  f"confirmation {ind['delai_confirmation_min']} min, {ind['surface_brulee_ha']} ha ({r['calcul_s']} s)")
    from sim.report import INDICATEURS
    out = {"type": "campagne", "nom": camp["nom"], "description": camp.get("description", ""),
           "date": time.strftime("%Y-%m-%d %H:%M"), "duree_min": camp.get("duree_min", 90), "graines": camp["graines"],
           "scenario": camp.get("scenario", []), "commun": camp.get("commun", {}),
           "indicateurs": {k: {"libelle": v[0], "unite": v[1], "sens": v[2], "famille": v[3]} for k, v in INDICATEURS.items()},
           "variantes": []}
    for v in camp["variantes"]:
        runs = sorted((r for r in results if r["variante"] == v["nom"]), key=lambda r: r["graine"])
        out["variantes"].append({"nom": v["nom"], "modifs": v.get("modifs", {}), "description": v.get("description", ""),
                                 "runs": runs, "synthese": synthese(runs)})
    slug = re.sub(r"[^a-z0-9]+", "-", camp["nom"].lower()).strip("-")[:40]
    dest = ROOT / "data" / "bilans" / f"campagne-{slug}-{time.strftime('%Y%m%d-%H%M')}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Terminé en {(time.perf_counter() - t0) / 60:.1f} min : {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
