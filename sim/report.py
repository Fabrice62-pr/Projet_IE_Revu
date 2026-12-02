"""Bilan d'une simulation : indicateurs calculés avec la VÉRITÉ TERRAIN (instants réels des départs de feu),
pour comparer des configurations (tools/campagne.py, page « Bilan » du poste de commandement).

Chaque indicateur a une unité et un sens (« bas » : plus petit = meilleur). Les délais de détection sont
mesurés depuis le départ de feu réel jusqu'à la première alerte puis la confirmation de l'incident qui le
concerne (incident à moins de 2 km du départ, créé après lui).
"""
from __future__ import annotations

import math
import statistics

INDICATEURS = {
    # clé : (libellé, unité, sens, famille)
    "delai_alerte_min": ("Délai départ de feu → première alerte", "min", "bas", "Détection"),
    "delai_confirmation_min": ("Délai départ de feu → feu confirmé", "min", "bas", "Détection"),
    "feux_detectes_pct": ("Départs de feu détectés", "%", "haut", "Détection"),
    "fausses_alertes": ("Fausses alertes confirmées (feu de camp, barbecue, braises)", "", "bas", "Détection"),
    "decisions_pc": ("Décisions demandées au PC (moyens au sol)", "", "info", "Détection"),
    "surface_brulee_ha": ("Surface parcourue par le feu", "ha", "bas", "Lutte"),
    "feux_eteints_pct": ("Feux déclarés éteints", "%", "haut", "Lutte"),
    "feux_etablis_pct": ("Feux devenus établis", "%", "bas", "Lutte"),
    "delai_premiere_boule_min": ("Délai départ de feu → première boule", "min", "bas", "Lutte"),
    "delai_attaque_sol_min": ("Délai départ de feu → première attaque au sol", "min", "bas", "Lutte"),
    "boules_larguees": ("Boules extinctrices larguées", "", "info", "Lutte"),
    "boules_efficaces_pct": ("Boules efficaces", "%", "haut", "Lutte"),
    "cellules_eteintes_pompiers": ("Cellules éteintes par les pompiers", "", "info", "Lutte"),
    "heures_vol": ("Heures de vol (flotte)", "h", "info", "Flotte"),
    "distance_km": ("Distance parcourue (flotte)", "km", "info", "Flotte"),
    "retours_auto": ("Retours automatiques (batterie, vent, liaison)", "", "bas", "Flotte"),
    "pertes_liaison": ("Pertes de liaison radio", "", "bas", "Flotte"),
    "relais_deployes": ("Relais radio déployés", "", "info", "Flotte"),
    "demandes_aide": ("Demandes d'aide entre drones", "", "info", "Entraide"),
    "aides_acceptees": ("Aides acceptées", "", "info", "Entraide"),
    "confirmations_soi_meme": ("Confirmations par le drone qui a vu le feu", "", "info", "Entraide"),
    "delai_aide_s": ("Délai demande → acceptation", "s", "bas", "Entraide"),
    "alertes_relayees": ("Alertes passées de voisin en voisin", "", "info", "Entraide"),
    "base_avancee_deploiements": ("Déploiements de la base avancée", "", "info", "Flotte"),
    "victimes": ("Victimes", "", "bas", "Secours"),
    "delai_admission_min": ("Délai blessure → admission à l'hôpital", "min", "bas", "Secours"),
    "personnes_evacuees": ("Visiteurs évacués", "", "info", "Secours"),
    "braconniers_reperes_pct": ("Groupes de braconniers repérés", "%", "haut", "Braconnage"),
    "braconniers_interpelles": ("Groupes interpellés", "", "haut", "Braconnage"),
    "cout_flotte_eur": ("Coût de la flotte de drones", "€", "bas", "Coût"),
}


class Bilan:
    def __init__(self, sim):
        self.sim = sim
        self.ignitions: list[dict] = []
        self.incidents: dict[str, dict] = {}
        self.counts = {k: 0 for k in ("retours_auto", "pertes_liaison", "relais_deployes", "base_avancee_deploiements",
                                      "boules", "boules_ok", "braconniers", "braconniers_reperes", "braconniers_interpelles",
                                      "personnes_evacuees", "fausses_alertes", "decisions_pc")}

    def on_event(self, name: str, data: dict, t: float) -> None:
        c = self.counts
        pos = data.get("position") if isinstance(data, dict) else None
        if name == "fire_detected" and pos:
            c["fausses_alertes"] += not self.sim.fire_near(pos[0], pos[-1], 300.0)
        if name == "fire_started" and pos:
            self.ignitions.append({"t": t, "x": pos[0], "z": pos[-1], "alerte": None, "confirme": None, "incident": None,
                                   "source": data.get("source")})
        elif name in ("vision_smoke", "vision_fire", "fire_reported", "fire_detected") and pos:
            inc = data.get("incident")
            ig = self._ignition(pos[0], pos[-1], t, inc)
            if ig is not None:
                ig["alerte"] = ig["alerte"] if ig["alerte"] is not None else t
                ig["incident"] = ig["incident"] or inc
                if name == "fire_detected" and ig["confirme"] is None:
                    ig["confirme"] = t
                    ig["par"] = data.get("role")
        elif name in ("fire_established", "fire_extinguished") and data.get("incident"):
            self.incidents.setdefault(data["incident"], {})[name] = t
        elif name == "fire_attack_started" and data.get("incident"):
            self.incidents.setdefault(data["incident"], {}).setdefault("attaque_sol", t)
        elif name in ("battery_low", "flight_restricted", "link_failsafe"):
            c["retours_auto"] += 1
        elif name == "ground_decision_requested":
            c["decisions_pc"] += 1
        elif name == "link_lost":
            c["pertes_liaison"] += 1
        elif name == "relay_deployed":
            c["relais_deployes"] += 1
        elif name == "forward_base_deploying":
            c["base_avancee_deploiements"] += 1
        elif name == "ball_dropped":
            if data.get("incident"):
                self.incidents.setdefault(data["incident"], {}).setdefault("boule", t)
            c["boules"] += 1
            c["boules_ok"] += bool(data.get("success"))
        elif name == "poachers_detected":
            c["braconniers_reperes"] += 1
        elif name == "poachers_arrested":
            c["braconniers_interpelles"] += 1
        elif name == "park_evacuated":
            c["personnes_evacuees"] += int(data.get("evacuated") or 0)

    def _ignition(self, x: float, z: float, t: float, inc) -> dict | None:
        for ig in self.ignitions:                     # incident déjà associé à un départ de feu
            if inc and ig["incident"] == inc:
                return ig
        best, bd = None, 2000.0
        for ig in self.ignitions:
            d = math.hypot(ig["x"] - x, ig["z"] - z)
            if ig["t"] <= t and d < bd:
                best, bd = ig, d
        return best

    def report(self) -> dict:
        sim = self.sim
        c = self.counts
        igs = self.ignitions
        def med(v):
            return round(statistics.median(v), 2) if v else None
        alert = [(ig["alerte"] - ig["t"]) / 60 for ig in igs if ig["alerte"] is not None]
        conf = [(ig["confirme"] - ig["t"]) / 60 for ig in igs if ig["confirme"] is not None]
        incs = [self.incidents.get(ig["incident"], {}) for ig in igs if ig["incident"]]
        def first(key):
            return [(self.incidents[ig["incident"]][key] - ig["t"]) / 60 for ig in igs
                    if ig["incident"] and key in self.incidents.get(ig["incident"], {})]
        drones = sim.fleet.drones
        mesh = sim.fleet.mesh.stats
        cas = sim.civil.casualties
        adm = [(cc["t_done"] - cc["t_injured"]) / 60 for cc in cas if cc["status"] == "admis" and "t_done" in cc]
        poach = sum(1 for _ in range(self.sim.civil._next_id["BRA"] - 1))
        cost = sum(d.m.cost for d in drones) + len(sim.fleet.posts) * float(sim.fleet.fcfg.get("poste_cout_eur", 450))
        ind = {
            "delai_alerte_min": med(alert),
            "delai_confirmation_min": med(conf),
            "feux_detectes_pct": round(100 * len(alert) / len(igs), 1) if igs else None,
            "fausses_alertes": c["fausses_alertes"],
            "decisions_pc": c["decisions_pc"],
            "surface_brulee_ha": sim.fire.stats()["burnt_area_ha"],
            "feux_eteints_pct": round(100 * sum("fire_extinguished" in i for i in incs) / len(igs), 1) if igs else None,
            "feux_etablis_pct": round(100 * sum("fire_established" in i for i in incs) / len(igs), 1) if igs else None,
            "delai_premiere_boule_min": med(first("boule")),
            "delai_attaque_sol_min": med(first("attaque_sol")),
            "boules_larguees": c["boules"],
            "boules_efficaces_pct": round(100 * c["boules_ok"] / c["boules"], 1) if c["boules"] else None,
            "cellules_eteintes_pompiers": sum(getattr(v, "extinguished", 0) for v in sim.ground.vehicles),
            "heures_vol": round(sum(d.flight_s for d in drones) / 3600, 2),
            "distance_km": round(sum(d.distance_m for d in drones) / 1000, 1),
            "retours_auto": c["retours_auto"],
            "pertes_liaison": c["pertes_liaison"],
            "relais_deployes": c["relais_deployes"],
            "demandes_aide": mesh["demandes"],
            "aides_acceptees": mesh["acceptees"],
            "confirmations_soi_meme": mesh["soi_meme"],
            "delai_aide_s": med(mesh["delais"]),
            "alertes_relayees": mesh["alertes_relayees"],
            "base_avancee_deploiements": c["base_avancee_deploiements"],
            "victimes": len(cas),
            "delai_admission_min": med(adm),
            "personnes_evacuees": c["personnes_evacuees"],
            "braconniers_reperes_pct": round(100 * c["braconniers_reperes"] / poach, 1) if poach else None,
            "braconniers_interpelles": c["braconniers_interpelles"],
            "cout_flotte_eur": round(cost),
        }
        return {
            "uid": sim.uid, "graine": sim.seed, "duree_simulee_min": round(sim.t / 60, 1), "zone": sim.world.zone,
            "scenario": sim.cfg.get("scenario", ""),
            "flotte": {k: v for k, v in sim.cfg.get("flotte", {}).get("composition", {}).items()},
            "indicateurs": ind,
            "departs_de_feu": [{"t_min": round(ig["t"] / 60, 1), "source": ig["source"],
                                "alerte_min": None if ig["alerte"] is None else round((ig["alerte"] - ig["t"]) / 60, 1),
                                "confirme_min": None if ig["confirme"] is None else round((ig["confirme"] - ig["t"]) / 60, 1),
                                "confirme_par": ig.get("par"), "incident": ig["incident"]} for ig in igs],
        }
