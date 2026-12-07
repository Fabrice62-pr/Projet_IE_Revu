"""Planification de la surveillance : zone tracée par l'opérateur, massifs forestiers, plan de couverture.

Phase 1 : analyse de la zone.
  - forêt = forêt claire et forêt dense (classes de combustible 4 et 5, d'après ESA WorldCover) ; ni maquis, ni
    cultures, ni sol nu ; la végétation enclavée dans le bâti (jardins, parcs urbains) n'est pas comptée ;
  - les trouées d'une cellule (piste, petite clairière) ne coupent pas un massif (fermeture morphologique) ;
  - un massif est un ensemble de cellules de forêt qui se touchent ; les bosquets de moins de
    « massif_min_ha » (5 ha) sont écartés, sauf les bosquets à risque (« bosquets_risque ») : au moins
    « bosquet_min_ha » (1 ha) et une densité de risque d'au moins « bosquet_risque_min » fois la moyenne de la forêt
    de la carte ; ils entrent dans le plan comme de petits massifs (B1, B2…) ;
  - par massif : surface, altitude, part du risque de départ de feu (sim/world/risk.py), distance à la base.

Phase 2 : plan de couverture pour les drones choisis par l'opérateur (calcul : sim/coverage_plan.py) ; les drones
non choisis restent au sol (intervention sur ordre, ou entraide demandée par un autre drone).

Le résultat part vers le poste de commandement dans un message « coverage » (contours des massifs en
coordonnées locales x, z), gardé par le serveur pour les tableaux de bord qui se connectent ensuite.
"""
from __future__ import annotations

import math
import threading
import traceback

import cv2
import numpy as np

from . import coverage_export
from .coverage_exec import PlanRunner
from .coverage_plan import COLORS, Craft, Planner
from .patrol import inside_poly

FOREST = (4, 5)               # classes de combustible : forêt claire, forêt dense
MAX_VERTICES = 60


def poly_area(poly) -> float:
    return abs(sum(xa * zb - xb * za for (xa, za), (xb, zb) in zip(poly, list(poly[1:]) + [poly[0]]))) / 2


class Coverage:
    def __init__(self, sim, cfg: dict | None = None):
        self.sim, self.world, self.fleet = sim, sim.world, sim.fleet
        c = cfg or {}
        self.cfg = c
        self.min_ha = float(c.get("massif_min_ha", 5.0))
        self.groves = bool(c.get("bosquets_risque", True))          # piste (b) : bosquets à risque gardés
        self.grove_ha = float(c.get("bosquet_min_ha", 1.0))
        self.grove_risk = float(c.get("bosquet_risque_min", 1.5))
        self.close_cells = int(c.get("fermeture_cellules", 1))      # trouées comblées (en cellules de 30 m)
        self.hole_min_ha = float(c.get("trouee_affichee_ha", 2.0))  # clairières dessinées dans les contours
        self.simplify_m = float(c.get("simplification_m", 30.0))
        self.zone: list[tuple[float, float]] | None = None
        self.massifs: list[dict] = []
        self.labels: np.ndarray | None = None                      # massif (1..n) par cellule de la fenêtre, 0 ailleurs
        self.window: tuple[int, int, int, int] | None = None        # r0, c0, r1, c1 (exclus)
        self.message: dict | None = None                            # dernier message envoyé (renvoyé à la reconnexion)
        self.analysis: dict | None = None                           # résultat de l'analyse (gardé avec le plan)
        self.plan: dict | None = None                               # plan calculé : circuits par drone, jour et nuit
        self._job = 0                                               # calcul du plan en cours (en tâche de fond)
        # calcul en cours : la boucle temps réel (sim/__main__.py) suspend le temps simulé. Le calcul, en Python pur,
        # partage le GIL avec la simulation ; à vitesse x64 les deux se freinent au point de couper la liaison avec le PC
        self.busy = False
        self.run = PlanRunner(self, c)                              # exécution du plan validé (phase 3)
        self.auto = c.get("auto")                                   # campagnes : plan calculé et lancé au départ
        self._auto_done = False

    # ------------------------------------------------------------- ordres
    def command(self, a: dict) -> str:
        kind = a.get("type")
        if kind == "coverage_analyse":
            return self.analyse([tuple(p) for p in a["polygon"]])
        if kind == "coverage_plan":
            return self.compute_plan(list(a.get("drones") or []), float(a.get("part_thermique", self.cfg.get("part_thermique", 0.3))))
        if kind == "coverage_launch":
            if self.plan is None:
                return "Aucun plan calculé à lancer"
            if self.run.active:
                self.run.stop(self.sim.t)
            return self.run.start(self.plan, self.sim.t)
        if kind == "coverage_stop":
            return self.run.stop(self.sim.t)
        if kind == "coverage_single":                               # passage unique (mission ponctuelle) ou boucle
            return self.run.set_single(bool(a.get("on", True)), self.sim.t)
        if kind == "coverage_export":                               # missions QGroundControl (.plan), en .zip
            if self.plan is None:
                return "Aucun plan calculé à exporter"
            msg = coverage_export.message(self)
            self.sim.outbox.append({**msg, "t": round(self.sim.t, 2)})
            return (f"Export QGroundControl : {msg['day']} sorties de jour, {msg['night']} de nuit, {msg['relais']} relais "
                    f"({msg['size'] / 1024:.0f} Ko)")
        if kind == "coverage_clear":
            if self.run.active:
                self.run.stop(self.sim.t)
            self.zone, self.massifs, self.labels, self.window = None, [], None, None
            self.analysis, self.plan = None, None
            self._send({"phase": "vide"})
            return "Planification effacée"
        return f"Ordre « {kind} » inconnu"

    def step(self, dt: float, t: float) -> None:
        if self.auto and not self._auto_done and t >= float(self.auto.get("t", 1.0)):
            self._auto_done = True
            self._auto_plan(t)
        self.run.step(dt, t)

    def _auto_plan(self, t: float) -> None:
        """« planification.auto » (campagnes) : zone, drones et part du thermique fixés dans la configuration ;
        plan calculé et lancé sans opérateur."""
        a, w = self.auto, self.world
        zone = a.get("zone", "emprise")
        if zone == "emprise":                                       # toute l'emprise du pack monde
            m = 300.0
            zone = [(w.x0 + m, w.z0 + m), (w.x1 - m, w.z0 + m), (w.x1 - m, w.z1 - m), (w.x0 + m, w.z1 - m)]
        self.analyse([tuple(p) for p in zone])
        ids = a.get("drones") or [d.id for d in self.fleet.drones if d.m.role == "sentinelle"]
        self.compute_plan(list(ids), float(a.get("part_thermique", self.cfg.get("part_thermique", 0.3))), sync=True)
        if a.get("passage_unique"):                                 # campagne : mission ponctuelle
            self.run.single = True
        if self.plan is not None:
            self.sim.log(self.run.start(self.plan, t), "cmd")

    def _send(self, body: dict) -> None:
        self.message = {"type": "coverage", "t": round(self.sim.t, 2), **body}
        self.sim.outbox.append(self.message)

    # ------------------------------------------------------------- analyse de la zone
    def analyse(self, poly: list[tuple[float, float]]) -> str:
        self._job += 1                                              # un plan en cours de calcul ne vaut plus
        w = self.world
        cell = w.cell
        xs, zs = [p[0] for p in poly], [p[1] for p in poly]
        r0, c0 = w.rc(min(xs), min(zs))
        r1, c1 = w.rc(max(xs), max(zs))
        r0, c0 = max(r0, 0), max(c0, 0)
        r1, c1 = min(r1 + 1, w.rows), min(c1 + 1, w.cols)
        if r1 - r0 < 2 or c1 - c0 < 2:
            self._send({"phase": "erreur", "error": "zone hors de la carte"})
            return "Analyse impossible : la zone est hors de la carte"
        # cellules dont le centre est dans la zone
        xx = w.x0 + (np.arange(c0, c1) + 0.5) * cell
        zz = w.z0 + (np.arange(r0, r1) + 0.5) * cell
        X, Z = np.meshgrid(xx, zz)
        inside = inside_poly(poly, X, Z)
        fuel = w.fuel[r0:r1, c0:c1]
        urban = w.urban[r0:r1, c0:c1]
        forest = inside & np.isin(fuel, FOREST) & (urban < 0.5)

        # massifs : forêt dont les trouées d'une cellule sont comblées, regroupée par contact (8 voisins)
        k = 2 * self.close_cells + 1
        closed = cv2.morphologyEx(forest.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)) & inside
        n, blob = cv2.connectedComponents(closed.astype(np.uint8), connectivity=8)
        lab = np.where(forest, blob, 0)                             # surfaces comptées sur la forêt seule
        ha = cell * cell / 1e4
        counts = np.bincount(lab.ravel(), minlength=n)
        keep = [i for i in range(1, n) if counts[i] * ha >= self.min_ha]
        keep.sort(key=lambda i: -counts[i])
        risk = w.risk[r0:r1, c0:c1]
        risk_all = float(w.risk.sum()) or 1.0
        ref = risk_all / max(int((w.fuel >= 4).sum()), 1)          # densité de risque moyenne de la forêt de la carte
        groves = []
        if self.groves:                                             # bosquets à risque : petits, mais gardés
            rb = np.bincount(lab.ravel(), weights=risk.ravel(), minlength=n)
            groves = [i for i in range(1, n) if self.grove_ha <= counts[i] * ha < self.min_ha
                      and rb[i] / counts[i] >= self.grove_risk * ref]
            groves.sort(key=lambda i: -rb[i] / counts[i])
        remap = np.zeros(n, np.int32)
        for j, i in enumerate(keep + groves, 1):
            remap[i] = j
        self.massif_ids = [""] + [f"M{j}" for j in range(1, len(keep) + 1)] + [f"B{j}" for j in range(1, len(groves) + 1)]
        lab = remap[lab]
        blob = remap[blob]                                          # massif trouées comprises (contours)

        dem = w.dem[r0:r1, c0:c1]
        dense = fuel == 5
        risk_zone = float(risk[forest].sum()) or 1.0
        bx, bz = self.fleet.base
        idx = lab.ravel()
        m = len(keep) + len(groves) + 1
        area = np.bincount(idx, minlength=m)
        rsum = np.bincount(idx, weights=risk.ravel(), minlength=m)
        dsum = np.bincount(idx, weights=dense.ravel(), minlength=m)
        asum = np.bincount(idx, weights=dem.ravel(), minlength=m)
        xsum = np.bincount(idx, weights=X.ravel(), minlength=m)
        zsum = np.bincount(idx, weights=Z.ravel(), minlength=m)

        massifs = []
        for j in range(1, m):
            cells = lab == j
            cx, cz = xsum[j] / area[j], zsum[j] / area[j]
            alts = dem[cells]
            far = float(np.hypot(X[cells] - bx, Z[cells] - bz).max())
            massifs.append({
                "id": self.massif_ids[j], "bosquet": j > len(keep), "area_ha": round(float(area[j] * ha), 1),
                "center": [round(float(cx), 1), round(float(cz), 1)],
                "alt": [round(float(alts.min())), round(float(asum[j] / area[j])), round(float(alts.max()))],
                "dense_pct": round(float(100 * dsum[j] / area[j])),
                "risk_pct": round(float(100 * rsum[j] / risk_zone), 1),          # part du risque de la zone
                "risk_density": round(float(rsum[j] / area[j] / (risk_all / max(int((w.fuel >= 4).sum()), 1))), 2),
                "dist_km": round(math.hypot(cx - bx, cz - bz) / 1000, 1),
                "far_km": round(far / 1000, 1),                                    # point du massif le plus loin de la base
                "polys": self._outline(blob == j, r0, c0),
            })

        forest_ha = float(forest.sum() * ha)
        kept_ha = sum(mm["area_ha"] for mm in massifs)
        stats = {
            "zone_ha": round(poly_area(poly) / 1e4),
            "forest_ha": round(forest_ha),
            "kept_ha": round(kept_ha),
            "forest_pct": round(100 * forest_ha / max(poly_area(poly) / 1e4, 1e-9), 1),
            "massifs": len(keep),
            "groves": {"count": len(groves), "ha": round(float(sum(counts[i] for i in groves) * ha), 1)},
            "small": {"count": int(sum(1 for i in range(1, n) if 0 < counts[i] * ha < self.min_ha)) - len(groves),
                      "ha": round(forest_ha - kept_ha, 1)},
            "dense_pct": round(100 * float((forest & dense).sum()) / max(int(forest.sum()), 1)),
            "risk_share_pct": round(100 * risk_zone / risk_all, 1) if forest.any() else 0.0,   # part du risque de toute la carte
            "alt": [round(float(dem[forest].min())), round(float(dem[forest].max()))] if forest.any() else None,
            "min_ha": self.min_ha,
        }
        self.zone, self.massifs, self.labels, self.window = poly, massifs, lab, (r0, c0, r1, c1)
        self.analysis = {"zone": [[round(x, 1), round(z, 1)] for x, z in poly], "stats": stats, "massifs": massifs}
        self.plan = None
        self._send({"phase": "analyse", **self.analysis, "fleet": self.fleet_info()})
        self.sim.log(f"Planification : zone de {stats['zone_ha'] / 100:.0f} km², {stats['massifs']} massif(s) forestier(s) "
                     f"de plus de {self.min_ha:g} ha et {len(groves)} bosquet(s) à risque, {kept_ha / 100:.1f} km² de forêt à surveiller "
                     f"({stats['small']['count']} bosquet(s) écarté(s), {stats['small']['ha']:.0f} ha)")
        return f"Zone analysée : {stats['massifs']} massif(s), {kept_ha / 100:.1f} km² de forêt"

    # ------------------------------------------------------------- flotte et plan de couverture
    def fleet_info(self) -> list[dict]:
        """Drones que l'opérateur peut affecter à la surveillance : base, autonomie, rayon d'action, capteurs."""
        out = []
        posts = {p["id"]: p["nom"] for p in self.fleet.posts}
        for d in self.fleet.drones:
            c = Craft(d, self.fleet, self.sim, self.cfg)
            use = "guet fumée et thermique" if c.smoke else "thermique" if c.swath > 0 else "relais radio" if c.role == "relais" else "aucun capteur"
            out.append({"id": d.id, "role": d.m.role, "name": d.m.name, "base": posts.get(d.post, "Base drones"),
                        "endurance_min": round(c.t_max / 60), "reach_km": round(c.reach_m / 1000, 1),
                        "swath_m": round(c.swath), "smoke": c.smoke, "use": use, "swap_min": round(c.swap / 60),
                        "state": d.state, "available": not d.failsafe and getattr(d, "external", None) is None})
        return out

    def compute_plan(self, ids: list[str], part: float, sync: bool = False) -> str:
        if self.analysis is None or self.labels is None:
            self._send({"phase": "erreur", "error": "tracez d'abord la zone à surveiller"})
            return "Plan impossible : aucune zone analysée"
        drones = [self.fleet.by_id[i] for i in ids if i in self.fleet.by_id]
        if not drones:
            self._send({"phase": "erreur", "error": "aucun drone choisi"})
            return "Plan impossible : aucun drone choisi"
        cfg = dict(self.cfg, part_thermique=max(0.0, min(0.8, part)))
        crafts = [Craft(d, self.fleet, self.sim, cfg) for d in drones]
        planner = Planner(self, crafts, cfg)                        # fige la zone analysée
        self._job += 1
        job, massifs, analysis = self._job, self.massifs, self.analysis

        def work():
            try:
                res = planner.run()
                if job == self._job:                                # pas remplacé par une demande plus récente
                    self._publish(res, crafts, cfg, massifs, analysis)
            except Exception:  # noqa: BLE001 — erreur du calcul : signalée au PC, la simulation continue
                tb = traceback.format_exc()
                print(tb)
                self._send({"phase": "erreur", "error": "erreur interne du calcul du plan (détail dans la console de python -m sim)"})
                self.sim.log("Plan de couverture : erreur interne — " + tb.strip().splitlines()[-1], "warn")
            finally:
                if job == self._job:
                    self.busy = False

        self.busy = True
        if sync:                                                    # campagne : plan calculé avant la suite
            work()
        else:
            threading.Thread(target=work, name="plan-couverture", daemon=True).start()
        return f"Calcul du plan de couverture : {len(crafts)} drone(s) ({', '.join(c.id for c in crafts)})"

    def _publish(self, res: dict, crafts: list, cfg: dict, massifs: list, analysis: dict) -> None:
        sectors = res["sectors"]
        color = {c.id: COLORS[k % len(COLORS)] for k, c in enumerate(crafts)}
        tot_ha = sum(s["forest_ha"] for s in sectors) or 1.0

        gpts = res["guet"]["points"]

        def idle_reason(c, kind: str) -> str:
            """Drone choisi sans circuit : pourquoi."""
            if not sectors and not gpts:
                return "aucune forêt à surveiller dans la zone"
            if c.swath <= 0 and not (c.smoke and kind == "jour"):
                return "pas de caméra adaptée" + (" (de nuit, seule la caméra thermique compte)" if c.smoke else "")
            pts = [s["center"] for s in sectors if c.swath > 0] + (list(gpts) if c.smoke and kind == "jour" else [])
            if pts and not any(c.reach_ok(p) for p in pts):
                far = min(math.hypot(p[0] - c.home[0], p[1] - c.home[1]) for p in pts) / 1000
                return f"hors de portée : forêt à {far:.1f} km de sa base, rayon d'action {c.reach_dir.min() / 1000:.1f} à {c.reach_m / 1000:.1f} km"
            return "pas utile : les autres drones bouclent le cycle plus vite sans lui"

        def summary(routes: dict, kind: str) -> dict:
            owner, drones_out = {}, []
            for cid, r in routes.items():
                sim = r.simulate(keep_path=True)
                th = [t for t in r.tasks if t["kind"] == "thermique"]
                for t in th:
                    owner[t["sector"]] = cid
                c = r.c
                drones_out.append({"id": cid, "role": c.role, "color": color.get(cid, "#fff"), "cycle_s": round(sim["cycle_s"]),
                                   "swaps": sim["swaps"], "km": round(sim["km"], 1), "sorties": sim["sorties"],
                                   "guet": len({t["path"][0] for t in r.tasks if t["kind"] == "guet"}),
                                   "repassages": sum(1 for t in r.tasks if t.get("repassage")) // max(1, r.lots),
                                   "lots": r.lots, "sectors": len(th),
                                   "thermal_ha": round(sum(self._sec[t["sector"]]["forest_ha"] for t in th)),
                                   "sortie_min": round(c.t_max / 60), "swath_m": round(c.swath),
                                   "idle": None if sim["sorties"] else idle_reason(c, kind)})
            busy = [d for d in drones_out if d["sorties"]]
            cyc = max((d["cycle_s"] for d in busy), default=0)
            ha = sum(s["forest_ha"] for s in sectors if s["id"] in owner)
            risk = sum(s["risk_share"] for s in sectors if s["id"] in owner)
            return {"cycle_s": cyc, "drones": drones_out, "owner": owner,
                    "thermal_forest_pct": round(100 * ha / tot_ha, 1), "thermal_risk_pct": round(100 * risk, 1)}

        self._sec = {s["id"]: s for s in sectors}
        day, night = summary(res["day"], "jour"), summary(res["night"], "nuit")
        cyc = {d["id"]: d["cycle_s"] for d in day["drones"]}
        cyc_n = {d["id"]: d["cycle_s"] for d in night["drones"]}
        # point de guet le plus proche : la Sentinelle qui surveille le secteur à la fumée, et le plus long intervalle entre
        # deux passages sur ce point (un point repassé est vu plus souvent qu'une fois par cycle)
        gp_owner, gap, visits = [], {}, {}
        for cid, r in res["day"].items():
            sim_t = r.simulate(times=True)
            T = sim_t["cycle_s"]
            ts = {}
            for t, a in zip(r.tasks, sim_t["arrive"]):
                if t["kind"] == "guet" and a is not None:
                    ts.setdefault(t["path"][0], []).append(a)
            for p, v in ts.items():
                v.sort()
                gap[p] = max([b - a for a, b in zip(v, v[1:])] + [T - v[-1] + v[0]])
                visits[p] = len(v)
                gp_owner.append((p, cid))
        # rotation : la forêt est quadrillée en plusieurs cycles de guet ; le guet fumée garde son propre rythme
        day["guet_s"] = round(max(gap.values())) if gap else None
        out_ha = sum(s["forest_ha"] for s in sectors if s["id"] not in night["owner"])
        unreach = [s["id"] for s in sectors if s["id"] not in night["owner"]]
        link = res["radio"].get("sector_link", [])
        sec_out = []
        for k, s in enumerate(sectors):
            gp = min(gp_owner, key=lambda p: math.hypot(p[0][0] - s["center"][0], p[0][1] - s["center"][1])) if gp_owner else None
            g = gp[1] if gp else None
            s["guet_owner"], s["guet_gap"] = g, gap.get(gp[0]) if gp else None
            sec_out.append({"id": s["id"], "poly": [[round(x, 1), round(z, 1)] for x, z in s["poly"]],
                            "shape": [[list(q) for q in ring] for ring in s.get("shape", [])],
                            "center": [round(s["center"][0], 1), round(s["center"][1], 1)], "ha": round(s["forest_ha"], 1),
                            "rd": round(s["risk_density"], 2), "massif": s["massif"], "day": day["owner"].get(s["id"]),
                            "night": night["owner"].get(s["id"]), "guet": g, "link": link[k] if k < len(link) else None})
        revisit = {}
        for m in massifs:
            ss = [s for s in sectors if s["massif"] == m["id"]]
            if not ss:
                continue
            ha = sum(s["forest_ha"] for s in ss) or 1.0
            g = [s["guet_gap"] or cyc.get(s["guet_owner"], 0) for s in ss if s["guet_owner"]]
            td = [s for s in ss if s["id"] in day["owner"]]
            tn = [s for s in ss if s["id"] in night["owner"]]
            revisit[m["id"]] = {"guet_s": max(g) if g else None,
                                "thermal_day_pct": round(100 * sum(s["forest_ha"] for s in td) / ha),
                                "thermal_day_s": max((cyc.get(day["owner"][s["id"]], 0) for s in td), default=None),
                                "night_pct": round(100 * sum(s["forest_ha"] for s in tn) / ha),
                                "night_s": max((cyc_n.get(night["owner"][s["id"]], 0) for s in tn), default=None)}
        for x in (day, night):
            x.pop("owner")
        n_sent = sum(1 for c in crafts if c.smoke)                  # la courbe (calcul allégé) reprend les valeurs exactes du plan
        for q in res.get("curve", []):
            if q["sentinelles"] == n_sent:
                q.update(day_s=round(day["guet_s"] or day["cycle_s"]), night_s=round(night["cycle_s"]),
                         night_cover=night["thermal_forest_pct"])
        warnings = []
        if not any(c.smoke for c in crafts):
            warnings.append("Aucune Sentinelle choisie : pas de guet fumée, le jour comme la nuit le plan est en thermique seul.")
        if out_ha > 0:
            warnings.append(f"{out_ha:.0f} ha de forêt hors de portée des drones choisis ({len(unreach)} secteur(s)).")
        if res["guet"]["points"] and res["guet"]["coverage"] < 0.95:
            warnings.append(f"Le relief cache encore {100 * (1 - res['guet']['coverage']):.0f} % de la forêt au guet fumée (vue depuis 120 m).")
        far = sorted({d["id"] for x in (day, night) for d in x["drones"] if (d["idle"] or "").startswith("hors de portée")})
        if far:
            warnings.append(f"{', '.join(far)} : zone hors de portée depuis leur base, ils restent au sol (détail au survol du tableau).")
        relays = [c for c in crafts if c.role == "relais"]
        if res["radio"]["with_relays_pct"] < 100 and relays:
            warnings.append(f"Liaison radio : {100 - res['radio']['with_relays_pct']:.0f} % des secteurs restent masqués malgré les relais.")
        elif res["radio"]["direct_pct"] < 100 and not relays:
            warnings.append(f"Liaison radio : {100 - res['radio']['direct_pct']:.0f} % des secteurs sont masqués par le relief ; des Relais aideraient.")
        self.plan = {"drones": [c.id for c in crafts], "part_thermique": cfg["part_thermique"], "day": res["day"], "night": res["night"],
                     "sectors": sectors, "relays": res["radio"]["relays"], "guet": res["guet"]["points"]}
        body = {
            "phase": "plan", **analysis, "fleet": self.fleet_info(),
            "plan": {"drones": [c.id for c in crafts], "colors": color, "part_thermique": cfg["part_thermique"],
                     "sector_m": res.get("sector_m", cfg.get("secteur_m", 1000)), "sectors": sec_out,
                     "guet": {"points": [[round(x, 1), round(z, 1)] for x, z in res["guet"]["points"]],
                              "visits": [visits.get(tuple(p), 0) for p in res["guet"]["points"]],
                              "risk_pct": [round(100 * res["guet"].get("weights", {}).get(tuple(p), 0.0), 1) for p in res["guet"]["points"]],
                              "coverage_pct": round(100 * res["guet"]["coverage"], 1), "range_m": cfg.get("guet_portee_m", 6000)},
                     "day": day, "night": night, "radio": {k: v for k, v in res["radio"].items() if k != "sector_link"},
                     "out_of_reach": {"ha": round(out_ha), "sectors": len(unreach)}, "revisit": revisit,
                     "curve": res.get("curve", []), "warnings": warnings, "ms": res["ms"]}}
        self._send(body)
        fmt = lambda s: f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.1f} h"
        rot = day.get("guet_s") and day["guet_s"] < day["cycle_s"] - 60
        self.sim.log(f"Plan de couverture ({len(crafts)} drone(s), calcul {res['ms'] / 1000:.1f} s) : jour, "
                     + (f"forêt quadrillée en {fmt(day['cycle_s'])} (guet toutes les {fmt(day['guet_s'])})" if rot else f"cycle {fmt(day['cycle_s'])}")
                     + f"{f', guet fumée {100 * res['guet']['coverage']:.0f} % de la forêt' if res['guet']['points'] else ''}, thermique "
                     f"{day['thermal_forest_pct']:.0f} % ; nuit, cycle {fmt(night['cycle_s'])} pour {night['thermal_forest_pct']:.0f} % de la forêt")

    def _outline(self, mask: np.ndarray, r0: int, c0: int) -> list[list[list[list[float]]]]:
        """Contours du massif en coordonnées locales : [[anneau extérieur, trouée, ...], ...] (une entrée par morceau)."""
        w = self.world
        img = np.pad(mask.astype(np.uint8), 1)
        contours, hier = cv2.findContours(img, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hier is None:
            return []
        eps = self.simplify_m / w.cell
        min_hole = self.hole_min_ha * 1e4 / (w.cell * w.cell)

        def ring(cnt):
            pts = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
            if len(pts) < 3:
                return None
            return [[round(w.x0 + (c0 + px - 1 + 0.5) * w.cell, 1), round(w.z0 + (r0 + py - 1 + 0.5) * w.cell, 1)] for px, py in pts]

        parts: dict[int, list] = {}
        for i, (cnt, h) in enumerate(zip(contours, hier[0])):
            if h[3] < 0:
                r = ring(cnt)
                if r:
                    parts[i] = [cv2.contourArea(cnt), r]
        for cnt, h in zip(contours, hier[0]):
            if h[3] >= 0 and h[3] in parts and cv2.contourArea(cnt) >= min_hole:
                r = ring(cnt)
                if r:
                    parts[h[3]].append(r)
        return [p[1:] for p in sorted(parts.values(), key=lambda p: -p[0])]
