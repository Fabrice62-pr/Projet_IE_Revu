"""Avis de YOLO sur chaque feu, et demande de décision au poste de commandement (PC) pour les moyens au sol.

Le seuil thermique décide seul des alertes et des drones. YOLO (python -m server.analyzer) note les mêmes images ; son
score par feu est la moyenne de sa confiance sur les dernières images où le seuil voit le point chaud (0 quand YOLO n'y voit
pas de feu).
    - YOLO confirme (score haut, assez d'images) : message au PC, qui déploie d'urgence les moyens au sol, ou non ;
    - YOLO ne confirme pas, ou n'a pas d'avis après un délai : le PC est prévenu aussi, avec le score. Un feu que YOLO
      raterait ne reste donc pas sans décision ;
    - YOLO arrêté (aucun analyseur connecté) : les moyens au sol partent selon les règles, comme avant.
inc["sol"] : « auto » (règles), « yolo » (avis attendu), « attente » (décision du PC attendue), « oui », « non ».

Indices affichés avec le score, sans effet sur lui : surface chaude qui grandit ou non, site de loisirs ou cellules brûlées
tout près. Réglages : section « vision.yolo » de data/sim/config.json.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from .world.fire import BURNING, BURNT

CLOSED = {"eteint", "leve", "fusionne"}


def box_ground(ground, box) -> tuple[float, float] | None:
    """Point au sol (moyenne des sous-rayons valides) d'une boîte normalisée de l'image."""
    xs, zs, ok = ground
    h, w = xs.shape
    x0, y0, x1, y1 = box
    sl = (slice(max(0, int(y0 * h)), max(int(y0 * h) + 1, math.ceil(y1 * h))), slice(max(0, int(x0 * w)), max(int(x0 * w) + 1, math.ceil(x1 * w))))
    m = ok[sl]
    return (float(xs[sl][m].mean()), float(zs[sl][m].mean())) if m.any() else None


class YoloJudge:
    def __init__(self, sim):
        self.sim = sim
        c = (sim.cfg.get("vision") or {}).get("yolo") or {}
        self.enabled = bool(c.get("actif", True))
        self.yes = float(c.get("score_confirme", 0.6))
        self.no = float(c.get("score_refuse", 0.3))
        self.n_yes = int(c.get("images_confirme", 3))
        self.n_no = int(c.get("images_refuse", 6))
        self.delay = float(c.get("delai_s", 120))
        self.remind = float(c.get("rappel_s", 120))
        self.model: str | None = None
        self.frames: dict[str, deque] = {}
        self.obs: dict[str, dict] = {}               # incident -> {"scores", "areas", "drone"}
        self._acc = 0.0
        self.site_xz = [(float(x), float(z)) for x, z in (sim.world.frame.to_xz(s["lat"], s["lon"])
                        for s in sim.world.places.get("sites_visiteurs", []))]

    @property
    def active(self) -> bool:
        return self.enabled and self.model is not None

    def set_model(self, model: str | None) -> None:
        if model == self.model:
            return
        self.model = model
        self.sim.log(f"YOLO connecté ({model}) : les moyens au sol attendent la décision du PC" if model else
                     "YOLO arrêté : les moyens au sol partent de nouveau selon les règles", "info" if model else "warn")

    # ------------------------------------------------------------- images
    def record(self, d, cam, ground, t: float) -> None:
        """Image prise par un drone : gardée le temps que YOLO réponde (seulement si un point chaud y est vu)."""
        if not self.active or not d.frame_info.get("det"):
            return
        c = d.frame_info["cam"]
        hot = []
        for b in d.frame_info["det"]:
            p = box_ground(ground, b["box"])
            if p:
                dist = math.dist((c["x"], c["y"], c["z"]), (p[0], self.sim.world.height_at(*p), p[1]))
                w, h = b["box"][2] - b["box"][0], b["box"][3] - b["box"][1]
                sin = max(0.15, (c["y"] - self.sim.world.height_at(*p)) / max(dist, 1.0))
                hot.append((p[0], p[1], w * cam.fov_x * dist * h * cam.fov_y * dist / sin))
        if hot:
            self.frames.setdefault(d.id, deque(maxlen=12)).append((round(t, 2), ground, hot))

    def on_result(self, drone: str, t, det: list) -> None:
        fr = next((f for f in reversed(self.frames.get(drone, ())) if t is not None and abs(f[0] - float(t)) < 0.06), None)
        if fr is None:
            return
        _, ground, hot = fr
        boxes = [(box_ground(ground, b["box"]), float(b.get("conf", 0))) for b in det if b.get("cls") == "feu"]
        for inc in self.sim.fleet.incidents:
            if inc["status"] in CLOSED:
                continue
            rad = max(200.0, min(400.0, 1.5 * inc["precision"]))
            def near(x, z):
                return math.hypot(x - inc["x"], z - inc["z"]) <= rad
            mine = [a for x, z, a in hot if near(x, z)]
            if not mine:
                continue
            o = self.obs.setdefault(inc["id"], {"scores": deque(maxlen=8), "areas": deque(maxlen=60), "n": 0, "drone": drone})
            o["scores"].append(max((c for p, c in boxes if p and near(*p)), default=0.0))
            o["areas"].append((float(t), sum(mine)))
            o["n"] += 1
            o["drone"] = drone

    # ------------------------------------------------------------- avis
    def opinion(self, inc: dict) -> dict:
        o = self.obs.get(inc["id"])
        if o is None or not o["scores"]:
            return {"score": None, "images": 0, "indices": self.hints(inc, None), "drone": inc["source"]}
        s = list(o["scores"])
        return {"score": round(100 * sum(s) / len(s)), "images": o["n"], "indices": self.hints(inc, o), "drone": o["drone"]}

    def growth(self, o: dict | None) -> float | None:
        """Surface chaude récente / au début (médianes), si les images couvrent au moins une minute."""
        a = list(o["areas"]) if o else []
        if len(a) < 6 or a[-1][0] - a[0][0] < 60.0:
            return None
        k = max(2, len(a) // 3)
        return float(np.median([x[1] for x in a[-k:]]) / max(1.0, np.median([x[1] for x in a[:k]])))

    def hints(self, inc: dict, o: dict | None) -> list[str]:
        out = []
        g = self.growth(o)
        if g is not None:
            out.append("surface chaude en hausse" if g > 1.3 else "surface chaude stable" if g > 0.6 else "surface chaude en baisse")
        if any(math.hypot(x - inc["x"], z - inc["z"]) < 150.0 for x, z in self.site_xz):
            out.append("site de loisirs à moins de 150 m")
        w, k = self.sim.world, self.sim.fleet.known
        r, c = w.rc(inc["x"], inc["z"])
        n = max(1, int(90.0 / w.cell))
        sub = k[max(r - n, 0):r + n + 1, max(c - n, 0):c + n + 1]
        if (sub == BURNT).any() and not (sub == BURNING).any():
            out.append("zone déjà brûlée (braises possibles)")
        return out

    # ------------------------------------------------------------- demande au PC
    def step(self, dt: float, t: float) -> None:
        self._acc += dt
        if self._acc < 2.0:
            return
        self._acc = 0.0
        for inc in self.sim.fleet.incidents:
            if inc["status"] in CLOSED or not inc["confirmed"]:
                continue
            if inc.get("sol") == "yolo":
                v = self.verdict(inc, t)
                if v:
                    self._ask(inc, v, t)
            elif inc.get("sol") == "attente" and self._update(inc, t):
                pass
            elif inc.get("sol") == "attente" and t - inc["decision"]["last"] >= self.remind and inc["decision"]["rappels"] < 3:
                inc["decision"]["last"] = t
                inc["decision"]["rappels"] += 1
                self.sim.radio("PC", "opérateur", "pompiers", f"{inc['id']} : décision attendue, déployer les moyens au sol ?", "haute")

    def _clear(self, o: dict) -> str | None:
        """Avis tranché par le score, sinon None."""
        if o["score"] is not None:
            if o["images"] >= self.n_yes and o["score"] >= 100 * self.yes:
                return "confirme"
            if o["images"] >= self.n_no and o["score"] <= 100 * self.no:
                return "non_confirme"
        return None

    def _update(self, inc: dict, t: float) -> bool:
        """L'avis se précise pendant que le PC réfléchit (un observateur est arrivé) : le PC est prévenu du changement."""
        o = self.opinion(inc)
        v = self._clear(o)
        if v is None or v == inc["decision"]["verdict"]:
            return False
        inc["decision"]["verdict"] = v
        self.sim.radio(o["drone"], "PC", "pompiers", f"{inc['id']} : " + ("YOLO confirme maintenant le feu" if v == "confirme" else
                       "YOLO ne confirme pas le feu") + f" (score {o['score']} %, {o['images']} images). Déployer les moyens au sol ?", "haute")
        self.sim.emit("yolo_opinion_changed", {"incident": inc["id"], "verdict": v, "score": o["score"], "images": o["images"]})
        return True

    def verdict(self, inc: dict, t: float) -> str | None:
        o = self.opinion(inc)
        v = self._clear(o)
        if v:
            return v
        if not self.active:
            return "sans_avis"
        if t - inc["t_confirm"] >= self.delay:
            return "non_confirme" if o["images"] >= self.n_yes else "sans_avis"
        return None

    def _ask(self, inc: dict, verdict: str, t: float) -> None:
        o = self.opinion(inc)
        inc["sol"] = "attente"
        inc["decision"] = {"verdict": verdict, "t": t, "last": t, "rappels": 0}
        fleet = self.sim.fleet
        what = {"confirme": f"YOLO confirme le feu {inc['id']} (score {o['score']} %, {o['images']} images)",
                "non_confirme": f"YOLO ne confirme pas {inc['id']} (score {o['score']} %, {o['images']} images)",
                "sans_avis": f"YOLO n'a pas d'avis sur {inc['id']}"}[verdict]
        extra = f" ; {', '.join(o['indices'])}" if o["indices"] else ""
        self.sim.radio(o["drone"], "PC", "pompiers", f"{what}{extra}. Déployer d'urgence les moyens au sol ?", "haute")
        self.sim.emit("ground_decision_requested", dict(fleet.incident_event(inc, t), verdict=verdict, score=o["score"],
                                                        images=o["images"], indices=o["indices"], drone=o["drone"]))

    def decide(self, iid: str, deploy: bool, t: float) -> str:
        """Décision du PC. Un « non » peut devenir « oui » tant que le feu est actif."""
        inc = self.sim.fleet.incident(iid)
        if inc is None or inc["status"] in CLOSED:
            return f"Décision sans effet : {iid} n'est plus actif"
        if inc.get("sol") in ("oui", "auto"):
            return f"{iid} : moyens au sol déjà engagés"
        if not inc["confirmed"]:
            return f"{iid} : pas encore confirmé par le seuil thermique"
        o = self.opinion(inc)
        inc["sol"] = "oui" if deploy else "non"
        inc.setdefault("decision", {"verdict": "sans_avis", "t": t, "last": t, "rappels": 0})["t_decision"] = t
        self.sim.emit("ground_approved" if deploy else "ground_refused",
                      dict(self.sim.fleet.incident_event(inc, t), score=o["score"], verdict=inc["decision"]["verdict"], drone=o["drone"],
                           delay_s=round(t - inc["decision"]["t"])))
        return f"Décision du PC sur {iid} : " + ("moyens au sol déployés" if deploy else "pas de moyens au sol")

    def state(self, inc: dict) -> dict:
        o = self.opinion(inc)
        return {"sol": inc.get("sol", "auto"), "yolo": {"score": o["score"], "images": o["images"], "indices": o["indices"],
                                                       "drone": o["drone"], "verdict": (inc.get("decision") or {}).get("verdict")}}
