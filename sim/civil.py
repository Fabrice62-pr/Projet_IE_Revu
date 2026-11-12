"""Acteurs civils et urgences : visiteurs, victimes et ambulances, bûcherons, braconniers, circulation.

Visiteurs : sites réels du paquet monde (campings, aires de pique-nique, belvédères, parcs). Leur nombre
suit l'heure (affluence de juillet). Ils voient le feu : un témoin appelle les secours (position
imprécise, ~400 m) quelques minutes après qu'un feu devient visible à moins de 1,5 km ; ils s'évacuent
à l'alerte (feu connu proche, ou ordre du PC) ; le feu peut les atteindre (brûlures, fumées).
Victimes : état qui se dégrade (légère, grave, critique) ; signalées par un témoin (position
approximative) ou repérées par un drone qui passe au-dessus (position exacte). Ambulances : trajet
par la route, approche à pied, recherche si la position est approximative, attente si le feu est trop
proche, soins, brancardage, transport, admission à l'hôpital.
Bûcherons : chantier de coupe le long d'une piste en journée, fuite si le feu approche.
Braconniers (coupe illégale) : arrivent par une route en bordure de zone, coupent, repartent ; repérés
par les drones qui passent à proximité ; fuient s'ils entendent des sirènes ; interpellés si les gardes
ou la police les rejoignent ; peuvent provoquer un départ de feu.
Circulation : voitures sur les grands axes (visuel ; elles évitent le feu).
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np

from .ground import Vehicle
from .world.fire import BURNING

SEV_ORDER = ["legere", "grave", "critique"]
CAUSE = {"brulure": "brûlures", "fumee": "intoxication par les fumées", "coupe": "accident de coupe", "chute": "chute"}
SITE_CAP = {"camp_site": 45, "picnic_site": 30, "park": 35, "viewpoint": 12, "attraction": 20, "nature_reserve": 15}
ACTIVE = ("au_sol", "secours_en_route", "soins", "evacuation", "transport")


def attendance(hour: float) -> float:
    """Affluence relative (0..1) d'un site de loisirs en été."""
    if hour < 7 or hour > 21.5:
        return 0.08
    return max(0.08, math.sin(math.pi * (hour - 7) / 14.5) ** 1.5)


class Civil:
    def __init__(self, sim):
        self.sim = sim
        self.w = w = sim.world
        self.g = sim.ground
        self.roads = self.g.roads
        self.cfg = sim.cfg.get("civils", {})
        self.rng = np.random.default_rng(sim.seed + 11)
        self.t_poach = float(self._c("braconniers", "premier_s", 900))
        self.casualties: list[dict] = []
        self.sites = self._sites()
        self.vehicles: list[Vehicle] = []
        self._acc = 0.0
        self._next_id = {"BRA": 1, "VICT": 1, "CAR": 1}
        hop = w.place("hopital")
        self.hospital = w.frame.to_xz(hop["lat"], hop["lon"]) if hop else (0.0, 0.0)
        for i in range(int(self._c("ambulances", "vehicules", 2))):
            self._vehicle(f"AMB-{i + 1}", "ambulance", self._road(*self.hospital, 4 * i), 2)
        saw = w.place("scierie")
        if saw and self._c("bucherons", "actifs", True):
            sx, sz = w.frame.to_xz(saw["lat"], saw["lon"])
            for i in range(int(self._c("bucherons", "vehicules", 1))):
                self._vehicle(f"GRU-{i + 1}", "bucherons", self._road(sx, sz, 4 * i), 3)
        for i in range(int(self._c("circulation", "voitures", 18))):
            self._spawn_car()

    def _c(self, section: str, key: str, default):
        return self.cfg.get(section, {}).get(key, default)

    def _road(self, x: float, z: float, offset: float = 0.0) -> tuple[float, float]:
        nx, nz = self.roads.pos(self.roads.nearest(x, z, self.g.main))
        return nx + offset, nz

    def _vehicle(self, uid: str, service: str, home, crew: int) -> Vehicle:
        v = Vehicle(uid, service, home, self.g)
        v.ctl = self
        v.crew_n = crew
        v.state = {"ambulance": "HOPITAL", "bucherons": "SCIERIE"}.get(service, "ROUTE")
        self.vehicles.append(v)
        return v

    # ------------------------------------------------------------- sites de visiteurs
    def _sites(self) -> list[dict]:
        out = []
        for s in self.w.places.get("sites_visiteurs", []):
            if s["type"] not in SITE_CAP:
                continue
            x, z = self.w.frame.to_xz(s["lat"], s["lon"])
            node = self.roads.nearest(x, z, self.g.main, max_d=1500)
            if node is None:
                continue
            out.append({"index": len(out), "name": s["nom"] if s["nom"] not in SITE_CAP else
                        {"camp_site": "Camping", "picnic_site": "Aire de pique-nique", "viewpoint": "Belvédère",
                         "park": "Parc", "attraction": "Site touristique"}.get(s["type"], s["nom"]),
                        "type": s["type"], "x": x, "z": z, "parking": self.roads.pos(node),
                        "cap": SITE_CAP[s["type"]], "present": 0.0, "people": [], "evacuating": False, "closed": False,
                        "evacuated": 0, "seen_fire": None, "reported": False, "alerted": False, "hurt": 0})
            if len(out) >= int(self._c("visiteurs", "sites_max", 10)):
                break
        return out

    def map_places(self) -> list[dict]:
        return [{"kind": "park", "name": s["name"], "index": s["index"], "center": [round(s["x"], 1), round(s["z"], 1)],
                 "zones": [{"center": [round(s["x"], 1), round(s["z"], 1)], "radius": 70}]} for s in self.sites]

    # ------------------------------------------------------------- évolution
    def step(self, dt: float, t: float) -> None:
        for v in list(self.vehicles):
            v.step(dt, t)
        self._acc += dt
        if self._acc < 5.0:
            return
        dt5, self._acc = self._acc, 0.0
        self._visitors(dt5, t)
        self._casualties(dt5, t)
        self._lumber(t)
        self._poachers(dt5, t)

    def _burning_within(self, x: float, z: float, radius: float, known: bool = False):
        """(nombre de cellules en feu à moins de radius, distance de la plus proche)."""
        w = self.w
        st = self.sim.fleet.known if known else self.sim.fire.state
        k = int(radius / w.cell) + 1
        r0, c0 = w.rc(x, z)
        ra, ca = max(r0 - k, 0), max(c0 - k, 0)
        rc = np.argwhere(st[ra:r0 + k + 1, ca:c0 + k + 1] == BURNING)
        if not len(rc):
            return 0, None
        d = np.hypot(w.x0 + (rc[:, 1] + ca + 0.5) * w.cell - x, w.z0 + (rc[:, 0] + ra + 0.5) * w.cell - z)
        d = d[d <= radius]
        return (len(d), float(d.min())) if len(d) else (0, None)

    # ------------------------------------------------------------- visiteurs
    def _visitors(self, dt: float, t: float) -> None:
        hour = self.sim.weather.hour
        fleet = self.sim.fleet
        for s in self.sites:
            n_true, d_true = self._burning_within(s["x"], s["z"], 1500)
            if s["evacuating"]:
                rate = 0.6 if self.g.near(s["x"], s["z"], 300) else 0.35          # personnes / s (voitures qui partent)
                left = min(s["present"], rate * dt)
                s["present"] -= left
                s["evacuated"] += left
                if s["present"] < 0.5:
                    s["present"] = 0.0
                    s["evacuating"] = False
                    s["closed"] = True
                    self.sim.emit("park_evacuated", {"park": s["index"], "name": s["name"], "evacuated": round(s["evacuated"]),
                                                     "position": [round(s["x"], 1), 0, round(s["z"], 1)]})
            elif s["closed"]:
                if n_true == 0 and (s.get("t_closed") or t) < t - 1800:
                    s["closed"] = False
                s.setdefault("t_closed", t)
            else:
                target = s["cap"] * attendance(hour)
                s["present"] += max(-dt / 40.0, min(dt / 40.0, target - s["present"]))
            # un témoin appelle les secours quelques minutes après qu'un feu devient visible
            if n_true and s["present"] >= 1 and not s["reported"]:
                s["seen_fire"] = s["seen_fire"] or t + float(self.rng.uniform(90, 360))
                if t >= s["seen_fire"]:
                    s["reported"] = True
                    rc = self._first_burning(s["x"], s["z"], 1500)
                    if rc is not None:
                        fx, fz = self.w.cell_center(*rc)
                        self._witness_report(s, fx, fz, t)
            # alerte d'évacuation : feu CONNU du PC à proximité
            n_known, d_known = self._burning_within(s["x"], s["z"], float(self._c("visiteurs", "rayon_alerte_m", 1500)), known=True)
            if n_known and s["present"] >= 1 and not s["evacuating"] and not s["alerted"]:
                s["alerted"] = True
                self.sim.emit("park_evacuation", {"park": s["index"], "name": s["name"], "visitors": round(s["present"]),
                                                  "distance": round(d_known), "position": [round(s["x"], 1), 0, round(s["z"], 1)]})
            # le feu atteint le site : blessés
            if s["present"] >= 1 and d_true is not None and d_true < 80 and s["hurt"] < 4:
                if self.rng.random() < 0.35 * dt / 30.0 * min(1.0, s["present"] / 10):
                    s["hurt"] += 1
                    s["present"] -= 1
                    self.injure("visiteur", s["x"] + self.rng.normal(0, 40), s["z"] + self.rng.normal(0, 40), t,
                                cause="brulure" if d_true < 40 else "fumee")
            # positions des personnes (dispersées sur le site, vers le parking pendant l'évacuation)
            n = int(round(s["present"]))
            px, pz = s["parking"]
            k = 0.6 if s["evacuating"] else 0.0
            s["people"] = [(s["x"] + (px - s["x"]) * k + float(self.rng.normal(0, 30)),
                            s["z"] + (pz - s["z"]) * k + float(self.rng.normal(0, 30))) for _ in range(min(n, 60))]

    def _first_burning(self, x, z, radius):
        w = self.w
        k = int(radius / w.cell) + 1
        r0, c0 = w.rc(x, z)
        ra, ca = max(r0 - k, 0), max(c0 - k, 0)
        rc = np.argwhere(self.sim.fire.state[ra:r0 + k + 1, ca:c0 + k + 1] == BURNING)
        if not len(rc):
            return None
        d = np.hypot(rc[:, 0] + ra - r0, rc[:, 1] + ca - c0)
        r, c = rc[int(np.argmin(d))]
        return int(r) + ra, int(c) + ca

    def _witness_report(self, s: dict, fx: float, fz: float, t: float) -> None:
        """Appel d'un témoin : feu signalé au PC avec une position imprécise."""
        fleet = self.sim.fleet
        prec = 400.0
        det = {"x": fx + float(self.rng.normal(0, prec * 0.6)), "z": fz + float(self.rng.normal(0, prec * 0.6)), "precision_m": prec}
        inc = fleet._find(det["x"], det["z"], 2000, prec)
        reporter = SimpleNamespace(id=f"témoin ({s['name']})")
        if inc is None:
            inc = fleet._new_incident(reporter, det, t, "appel")
            fleet._fuse(inc, det)
        self.sim.radio("Témoin", "PC", "pc", f"appel d'un visiteur ({s['name']}) : fumée et flammes vues, position approximative "
                                             f"{fleet._latlon(det['x'], det['z'])} (± {prec:.0f} m). Alerte {inc['id']}.", "haute")
        self.sim.emit("fire_reported", {"incident": inc["id"], "reporter": reporter.id, "latlon": fleet._latlon(det["x"], det["z"]),
                                        "precision_m": prec, "position": [round(det["x"], 1), 0, round(det["z"], 1)]})

    def evacuate(self, index: int, t: float) -> bool:
        s = next((s for s in self.sites if s["index"] == index), None)
        if s is None or s["evacuating"] or s["present"] < 1:
            return False
        s["evacuating"] = True
        s["alerted"] = True
        self.sim.radio("PC", "visiteurs", "gardes", f"évacuation du site « {s['name']} » ({round(s['present'])} visiteurs).", "haute")
        return True

    # ------------------------------------------------------------- victimes
    def injure(self, kind: str, x: float, z: float, t: float, cause: str = "brulure", severity: str | None = None,
               witness: bool = True) -> dict:
        sev = severity or str(self.rng.choice(SEV_ORDER, p=[0.5, 0.35, 0.15]))
        vid = f"VICT-{self._next_id['VICT']}"
        self._next_id["VICT"] += 1
        c = {"victim_id": vid, "kind": kind, "name": vid, "cause": cause, "cause_label": CAUSE.get(cause, cause),
             "severity": sev, "health": {"legere": 85.0, "grave": 55.0, "critique": 30.0}[sev], "status": "au_sol",
             "x": x, "z": z, "known": False, "approx": False, "reported": None, "reporter": None, "ambulance": None,
             "t_injured": t, "t_reported": None, "t_report_due": t + float(self.rng.uniform(60, 240)) if witness else None}
        self.casualties.append(c)
        self.sim.emit("casualty_injured", self._data(c))
        return c

    def _data(self, c: dict) -> dict:
        x, z = (c["reported"] if c["known"] and c["reported"] else (c["x"], c["z"]))
        return {k: c[k] for k in ("victim_id", "kind", "name", "cause", "cause_label", "severity", "status", "reporter",
                                  "approx", "ambulance")} | {"health": int(round(c["health"])),
                                                              "position": [round(x, 1), round(self.w.height_at(x, z), 1), round(z, 1)]}

    def _report(self, c: dict, t: float, reporter: str, approx: bool) -> None:
        first = not c["known"]
        if not first and not (c["approx"] and not approx):
            return
        c["known"] = True
        c["approx"] = approx
        c["reporter"] = reporter
        c["t_reported"] = c["t_reported"] or t
        c["reported"] = (c["x"] + float(self.rng.normal(0, 45)), c["z"] + float(self.rng.normal(0, 45))) if approx else (c["x"], c["z"])
        self.sim.emit("casualty_reported", dict(self._data(c), first_report=first, latlon=self.sim.fleet._latlon(*c["reported"])))

    def _casualties(self, dt: float, t: float) -> None:
        rate = self._c("urgences", "degradation_par_minute", {"legere": 0.6, "grave": 2.0, "critique": 3.5})
        for c in self.casualties:
            if c["status"] not in ("au_sol", "secours_en_route"):
                continue
            c["health"] = max(0.0, c["health"] - rate[c["severity"]] * dt / 60.0)
            sev = "critique" if c["health"] < 25 else "grave" if c["health"] < 50 else c["severity"]
            if SEV_ORDER.index(sev) > SEV_ORDER.index(c["severity"]):
                c["severity"] = sev
            if c["health"] <= 0:
                if self._c("urgences", "deces", False):
                    c["status"] = "decede"
                    self.sim.emit("casualty_died", self._data(c))
                else:
                    c["health"] = 1.0
            # signalement : témoin (approximatif) ou drone qui passe au-dessus (exact)
            if not c["known"] and c["t_report_due"] is not None and t >= c["t_report_due"]:
                self._report(c, t, "témoin (téléphone)", True)
            if not c["known"] or c["approx"]:
                for d in self.sim.fleet.drones:
                    if d.flying and d.agl() < 140 and math.hypot(d.x - c["x"], d.z - c["z"]) < 150:
                        self._report(c, t, d.id, False)
                        self.sim.radio(d.id, "PC", "urgences", f"personne à terre repérée en thermique : {self.sim.fleet._latlon(c['x'], c['z'])}.", "haute")
                        break

    # ------------------------------------------------------------- ambulances
    def dispatch_ambulance(self, victim: str, t: float) -> Vehicle | None:
        waiting = [c for c in self.casualties if c["known"] and c["status"] == "au_sol"]
        if victim and victim != "auto":
            waiting = [c for c in waiting if c["victim_id"] == victim]
        if not waiting:
            return None
        c = max(waiting, key=lambda c: (SEV_ORDER.index(c["severity"]), -c["t_injured"]))
        ambs = [v for v in self.vehicles if v.service == "ambulance" and v.state == "HOPITAL"]
        if not ambs:
            return None
        v = min(ambs, key=lambda v: math.hypot(v.x - c["reported"][0], v.z - c["reported"][1]))
        if not v.drive(*c["reported"], "victime", t):
            return None
        v.state = "ROUTE"
        v.task = {"victim": c["victim_id"]}
        c["status"] = "secours_en_route"
        c["ambulance"] = v.id
        self.sim.emit("ambulance_dispatched", dict(self._data(c), unit_id=v.id, eta_min=round(v.eta_s() / 60, 1)))
        self.sim.radio("PC", v.id, "urgences", f"{v.id} : départ pour {c['victim_id']} ({c['cause_label']}, état {c['severity']}).")
        return v

    def _victim(self, v: Vehicle) -> dict | None:
        vid = (v.task or {}).get("victim")
        return next((c for c in self.casualties if c["victim_id"] == vid), None)

    def recall_ambulances(self, unit: str, t: float) -> list[Vehicle]:
        out = []
        for v in self.vehicles:
            if v.service == "ambulance" and v.state not in ("HOPITAL", "RETOUR") and unit in ("all", v.id):
                c = self._victim(v)
                if c and c["status"] == "secours_en_route":
                    c["status"] = "au_sol"
                    c["ambulance"] = None
                v.task = None
                v.drive(*v.home, "retour", t)
                v.state = "RETOUR"
                out.append(v)
        return out

    # ------------------------------------------------------------- arrivée / travail sur place
    def on_arrival(self, v: Vehicle, t: float, blocked: bool = False) -> None:
        p = v.purpose
        if v.service == "ambulance":
            c = self._victim(v)
            if p == "retour":
                v.state = "HOPITAL"
                v.crew = []
                if c and c["status"] == "transport":
                    c["status"] = "admis"
                    c["t_done"] = t
                    self.sim.emit("casualty_admitted", self._data(c))
                    self.sim.radio(v.id, "PC", "urgences", f"{c['victim_id']} admis à l'hôpital.")
                v.task = None
                self.sim.emit("ambulance_available", {"unit_id": v.id})
            elif c:
                v.state = "APPROCHE"
                v.walk = [v.x, v.z]
                self.sim.emit("ambulance_on_scene", dict(self._data(c), unit_id=v.id))
        elif v.service == "bucherons":
            v.state = "COUPE" if p == "chantier" else "SCIERIE"
            v.timer = float(self._c("bucherons", "duree_coupe_s", 2400)) if p == "chantier" else 600.0
        elif v.service == "braconniers":
            if p == "coupe":
                v.state = "COUPE"
                v.timer = float(self.rng.uniform(1500, 2400))
                if self.rng.random() < float(self._c("braconniers", "risque_feu", 0.12)):
                    v.fire_at = t + float(self.rng.uniform(300, v.timer))
            else:
                v.state = "PARTI"                         # sortis de la zone
                if not v.arrested and v.known:            # le PC ne sait rien d'un groupe jamais repéré
                    self.sim.emit("poachers_escaped", self._poach_ev(v))
        elif v.service == "circulation":
            self._car_route(v, t)

    def on_station(self, v: Vehicle, dt: float, t: float) -> None:
        if v.service == "ambulance":
            self._ambulance_work(v, dt, t)
        elif v.service == "bucherons":
            if v.state in ("COUPE", "SCIERIE"):
                v.timer -= dt
                if v.state == "COUPE":
                    self._crew_at(v, getattr(v, "cut", (v.x, v.z)), 25)
                if v.timer <= 0:
                    if v.state == "COUPE":
                        v.crew = []
                        v.drive(*v.home, "retour", t)
                        v.state = "RETOUR"
                    else:
                        v.state = "SCIERIE"
        elif v.service == "braconniers":
            if v.state == "COUPE":
                v.timer -= dt
                self._crew_at(v, v.cut, 30)
                if getattr(v, "fire_at", None) and t >= v.fire_at:
                    v.fire_at = None
                    self.sim.command({"type": "ignite", "position": [v.cut[0], v.cut[1]]}, source="braconniers (imprudence)")
                if v.timer <= 0:
                    self._poach_leave(v, t, flee=False)
        elif v.service == "circulation":
            self._car_route(v, t)

    def _crew_at(self, v: Vehicle, target, spread: float) -> None:
        tx, tz = target
        v.crew = [(tx + spread * math.cos(i * 2.3 + v.x), tz + spread * math.sin(i * 2.3 + v.z)) for i in range(v.crew_n)]

    def _ambulance_work(self, v: Vehicle, dt: float, t: float) -> None:
        c = self._victim(v)
        if c is None:
            if v.state != "HOPITAL":
                v.drive(*v.home, "retour", t)
                v.state = "RETOUR"
            return
        if v.state == "APPROCHE":
            n, d = self._burning_within(c["x"], c["z"], 80)
            if n:
                if not getattr(v, "waiting_noted", False):
                    v.waiting_noted = True
                    self.sim.radio(v.id, "PC", "urgences", f"{c['victim_id']} en zone de feu ({d:.0f} m) : attente.", "haute")
                v.state = "ATTENTE"
                return
            tx, tz = c["reported"] if c["approx"] else (c["x"], c["z"])
            if self._walk(v, tx, tz, 1.4, dt):
                if c["approx"] and math.hypot(c["x"] - tx, c["z"] - tz) > 15:
                    v.state = "RECHERCHE"
                    v.timer = 90.0
                else:
                    self._start_care(v, c, t)
        elif v.state == "ATTENTE":
            if not self._burning_within(c["x"], c["z"], 80)[0]:
                v.state = "APPROCHE"
        elif v.state == "RECHERCHE":
            v.timer -= dt
            if self._walk(v, c["x"], c["z"], 0.8, dt) or v.timer <= 0:
                v.walk = [c["x"], c["z"]]
                self._start_care(v, c, t)
        elif v.state == "SOINS":
            v.timer -= dt
            v.crew = [(c["x"] + 1.5, c["z"]), (c["x"] - 1.5, c["z"])]
            if v.timer <= 0:
                v.state = "BRANCARDAGE"
                c["status"] = "evacuation"
                self.sim.emit("casualty_evacuated", self._data(c))
        elif v.state == "BRANCARDAGE":
            if self._walk(v, v.x, v.z, 0.9, dt):
                c["status"] = "transport"
                v.crew = []
                v.drive(*v.home, "retour", t)
                v.state = "RETOUR"
            else:
                c["x"], c["z"] = v.walk
        if v.state in ("APPROCHE", "RECHERCHE", "BRANCARDAGE"):
            v.crew = [(v.walk[0] + 1.2, v.walk[1]), (v.walk[0] - 1.2, v.walk[1])]

    def _walk(self, v: Vehicle, tx: float, tz: float, speed: float, dt: float) -> bool:
        wx, wz = v.walk
        d = math.hypot(tx - wx, tz - wz)
        if d <= speed * dt:
            v.walk = [tx, tz]
            return True
        v.walk = [wx + (tx - wx) / d * speed * dt, wz + (tz - wz) / d * speed * dt]
        return False

    def _start_care(self, v: Vehicle, c: dict, t: float) -> None:
        v.state = "SOINS"
        v.timer = float(self._c("urgences", "soins_s", {"legere": 300, "grave": 600, "critique": 900})[c["severity"]])
        c["status"] = "soins"
        self.sim.emit("casualty_care_started", dict(self._data(c), unit_id=v.id))

    # ------------------------------------------------------------- bûcherons
    def _lumber(self, t: float) -> None:
        hour = self.sim.weather.hour
        for v in self.vehicles:
            if v.service != "bucherons":
                continue
            near, d = self._burning_within(v.x, v.z, float(self._c("bucherons", "fuite_m", 800)))
            if near and v.state in ("COUPE", "ROUTE") and v.purpose != "retour":
                v.crew = []
                v.drive(*v.home, "retour", t)
                v.state = "RETOUR"
                self.sim.emit("lumber_fleeing", {"unit": v.id, "distance": round(d), "position": [round(v.x, 1), 0, round(v.z, 1)]})
                self.sim.radio(v.id, "PC", "bucherons", f"feu à {d:.0f} m du chantier : évacuation de l'équipe.", "haute")
                continue
            ok_hours = 8 <= hour < 16
            if v.state == "SCIERIE" and v.timer <= 0 and ok_hours and self.sim.weather.danger() < 4 \
                    and self.sim.weather.wind_speed < 12:
                site = self._forest_track_point(v.home, 6000)
                if site is not None:
                    node_xy, cut = site
                    v.cut = cut
                    if v.drive(*node_xy, "chantier", t):
                        v.state = "ROUTE"

    def _forest_track_point(self, center, radius):
        roads, w = self.roads, self.w
        cx, cz = center
        idx = np.flatnonzero((roads.comp == self.g.main) & (np.hypot(roads.x - cx, roads.z - cz) < radius))
        for _ in range(40):
            i = int(idx[self.rng.integers(len(idx))])
            if not any(cls == "piste" for _, _, cls in roads.adj[i]):
                continue
            x, z = roads.pos(i)
            a = float(self.rng.uniform(0, 2 * math.pi))
            px, pz = x + 60 * math.cos(a), z + 60 * math.sin(a)
            r, c = w.rc(px, pz)
            if w.inside(r, c) and w.fuel[r, c] >= 4 and self.sim.fire.state[r, c] == 1:
                return (x, z), (px, pz)
        return None

    # ------------------------------------------------------------- braconniers
    def spawn_poachers(self, t: float, target=None) -> Vehicle | None:
        roads, w = self.roads, self.w
        if target is None:
            site = self._forest_track_point((0.0, 0.0), 8000)
            if site is None:
                return None
            node_xy, cut = site
        else:
            cut = (float(target[0]), float(target[1]))
            node_xy = roads.pos(roads.nearest(*cut, self.g.main))
        # entrée par une route en bordure de zone
        edge = np.flatnonzero((roads.comp == self.g.main) & ((roads.x < w.x0 + 1500) | (roads.x > w.x1 - 1500)
                                                              | (roads.z < w.z0 + 1500) | (roads.z > w.z1 - 1500)))
        e = int(edge[np.argmin(np.hypot(roads.x[edge] - cut[0], roads.z[edge] - cut[1]))])
        uid = f"BRA-{self._next_id['BRA']}"
        self._next_id["BRA"] += 1
        v = self._vehicle(uid, "braconniers", roads.pos(e), int(self._c("braconniers", "equipage", 3)))
        v.cut, v.exit, v.known, v.arrested, v.group = cut, roads.pos(e), False, False, self._next_id["BRA"] - 1
        if not v.drive(*node_xy, "coupe", t):
            self.vehicles.remove(v)
            return None
        v.state = "ROUTE"
        return v

    def _poach_ev(self, v: Vehicle) -> dict:
        return {"unit_id": v.id, "group": v.group, "count": v.crew_n, "state": v.state,
                "position": [round(v.x, 1), round(self.w.height_at(v.x, v.z), 1), round(v.z, 1)],
                "latlon": self.sim.fleet._latlon(v.x, v.z)}

    def _poach_leave(self, v: Vehicle, t: float, flee: bool) -> None:
        v.crew = []
        v.drive(*v.exit, "sortie", t)
        v.state = "FUITE" if flee else "DEPART"
        if flee:
            self.sim.emit("poachers_fleeing", dict(self._poach_ev(v), mode="en véhicule"))

    def _poachers(self, dt: float, t: float) -> None:
        if self._c("braconniers", "actifs", True) and t >= self.t_poach:
            lo, hi = self._c("braconniers", "intervalle_s", [1800, 3600])
            self.t_poach = t + float(self.rng.uniform(lo, hi))
            if sum(1 for v in self.vehicles if v.service == "braconniers" and v.state != "PARTI") < int(self._c("braconniers", "groupes_max", 1)):
                self.spawn_poachers(t)
        fleet, ground = self.sim.fleet, self.sim.ground
        for u in ground.vehicles:                       # poursuite : itinéraire vers la position actuelle
            f = (u.task or {}).get("follow")
            if f and t - u.task.get("t_follow", -1e9) > 30:
                pos = self.unit_position(f)
                van = next((v for v in self.vehicles if v.id == f), None)
                if pos is None or (van is not None and van.arrested):
                    continue                              # (la poursuite reste notée : rappel ciblé par la règle)
                u.task["t_follow"] = t
                if math.hypot(pos[0] - u.x, pos[1] - u.z) > 80:
                    u.drive(pos[0], pos[1], "mission", t)
        for v in list(self.vehicles):
            if v.service != "braconniers":
                continue
            if v.state == "PARTI" or (v.arrested and t - v.arrested > 120):
                self.vehicles.remove(v)
                continue
            if v.arrested:
                continue
            # repérage par un drone qui passe à proximité (thermique : véhicule et personnes chaudes)
            if not v.known:
                for d in fleet.drones:
                    if d.flying and math.hypot(d.x - v.x, d.z - v.z) < 350 and self.rng.random() < 0.5 * dt / 5:
                        v.known = True
                        self.sim.radio(d.id, "PC", "gardes", f"véhicule et {v.crew_n} personne(s) en coupe illégale : {fleet._latlon(v.x, v.z)}.", "haute")
                        self.sim.emit("poachers_detected", dict(self._poach_ev(v), drone=d.id))
                        break
            # sirènes : les gardes ou la police approchent
            for u in ground.vehicles:
                if u.service in ("garde", "police") and u.task and math.hypot(u.x - v.x, u.z - v.z) < 60:
                    v.arrested = t
                    v.state = "INTERPELLES"
                    v.path = []
                    v.crew = [(v.x + 4, v.z), (v.x - 4, v.z)]
                    self.sim.emit("poachers_arrested", dict(self._poach_ev(v), by=u.id))
                    self.sim.radio(u.id, "PC", "police" if u.service == "police" else "gardes", f"{v.crew_n} braconnier(s) interpellé(s) ({v.id}).", "haute")
                    break
                if u.service == "police" and u.task and u.state == "ROUTE" and v.state == "COUPE" \
                        and math.hypot(u.x - v.x, u.z - v.z) < float(self._c("braconniers", "sirene_m", 1200)):
                    self._poach_leave(v, t, flee=True)
                    break

    # ------------------------------------------------------------- circulation
    def _spawn_car(self) -> None:
        roads = self.roads
        major = np.flatnonzero(roads.comp == self.g.main)
        i = int(major[self.rng.integers(len(major))])
        v = self._vehicle(f"CAR-{self._next_id['CAR']}", "circulation", roads.pos(i), 0)
        self._next_id["CAR"] += 1
        v.state = "ROUTE"

    def _car_route(self, v: Vehicle, t: float) -> None:
        roads = self.roads
        for _ in range(6):
            i = int(self.rng.integers(len(roads.x)))
            if roads.comp[i] != self.g.main:
                continue
            if not any(cls in ("principale", "secondaire", "tertiaire", "urbaine") for _, _, cls in roads.adj[i]):
                continue
            if math.hypot(roads.x[i] - v.x, roads.z[i] - v.z) > 5000:
                continue
            if v.drive(*roads.pos(i), "balade", t):
                v.state = "ROUTE"
                return

    # ------------------------------------------------------------- télémétrie
    def units(self) -> list[dict]:
        out = []
        for v in self.vehicles:
            if v.service == "circulation":
                continue
            u = {"id": v.id, "kind": v.kind, "role": v.service, "state": v.state, "x": round(v.x, 1),
                 "y": round(self.w.height_at(v.x, v.z) + 1.5, 1), "z": round(v.z, 1),
                 "heading": int(round(math.degrees(v.heading))) % 360, "speed": round(v.speed, 1), "known": True}
            if v.service == "ambulance":
                u["victim"] = (v.task or {}).get("victim") or ""
            if v.service == "braconniers":
                u["known"] = bool(v.known)
                u["group"] = v.group
            out.append(u)
        return out

    def people(self, start_pid: int = 1000) -> list[list]:
        out, pid = [], start_pid
        for s in self.sites:
            for x, z in s["people"]:
                out.append([round(x, 1), round(z, 1), "visiteur", 0, pid])
                pid += 1
        kinds = {"ambulance": "ambulancier", "bucherons": "bucheron", "braconniers": "braconnier"}
        for v in self.vehicles:
            for x, z in v.crew:
                known = 0 if v.service == "braconniers" and not v.known else 1
                out.append([round(x, 1), round(z, 1), kinds.get(v.service, "visiteur"), known, pid])
                pid += 1
            if v.service == "circulation":
                out.append([round(v.x, 1), round(v.z, 1), "voiture", 0, pid])
                pid += 1
        return out

    def casualties_telemetry(self, t: float) -> list[dict]:
        out = []
        for c in self.casualties:
            if c["status"] in ("admis", "decede") and t - c.get("t_done", t) > 60:
                continue
            d = self._data(c)
            d["position"] = [round(c["x"], 1), round(self.w.height_at(c["x"], c["z"]), 1), round(c["z"], 1)]
            d["known"] = c["known"]
            d["reported"] = [round(c["reported"][0], 1), round(c["reported"][1], 1)] if c["known"] and c["reported"] else None
            d["t_injured"] = round(c["t_injured"], 1)
            d["t_reported"] = round(c["t_reported"], 1) if c["t_reported"] else None
            out.append(d)
        return out

    def parks(self) -> list[dict]:
        return [{"visitors": int(round(s["present"])), "evacuating": s["evacuating"], "name": s["name"]} for s in self.sites]

    def counts(self) -> dict:
        cs = self.casualties
        return {"casualties_waiting": sum(c["known"] and c["status"] == "au_sol" for c in cs),
                "casualties_in_care": sum(c["status"] in ("secours_en_route", "soins", "evacuation", "transport") for c in cs),
                "casualties_admitted": sum(c["status"] == "admis" for c in cs),
                "available_ambulances": sum(v.service == "ambulance" and v.state == "HOPITAL" for v in self.vehicles),
                "visitors_total": int(sum(s["present"] for s in self.sites)),
                "sites_evacuating": sum(s["evacuating"] for s in self.sites),
                "poachers_active": sum(v.service == "braconniers" and v.state not in ("PARTI",) and not v.arrested for v in self.vehicles)}

    # ------------------------------------------------------------- ordres (opérateur et règles)
    def command(self, a: dict, t: float) -> tuple[str, list]:
        kind = a["type"]
        if kind == "dispatch_ambulance":
            v = self.dispatch_ambulance(str(a.get("victim") or "auto"), t)
            return (f"{v.id} engagée" if v else "Aucune ambulance disponible ou aucune victime signalée en attente"), [v] if v else []
        if kind == "recall_ambulances":
            vs = self.recall_ambulances(str(a.get("unit") or "all"), t)
            return f"{', '.join(v.id for v in vs) or 'aucune ambulance'} rappelée(s)", vs
        if kind == "evacuate_park":
            ok = self.evacuate(int(a.get("park", 0)), t)
            return ("Évacuation lancée" if ok else "Site déjà évacué ou vide"), []
        if kind == "spawn_poachers":
            pos = a.get("position")
            v = self.spawn_poachers(t, pos if isinstance(pos, (list, tuple)) else None)
            return (f"Braconniers {v.id} en route" if v else "Pas d'emplacement pour les braconniers"), [v] if v else []
        if kind == "injure":
            p = a.get("position")
            c = self.injure("visiteur", float(p[0]), float(p[-1]), t, cause="chute", witness=True)
            return f"{c['victim_id']} blessé (démonstration)", []
        return f"Ordre « {kind} » inconnu", []

    def unit_position(self, uid: str):
        v = next((v for v in self.vehicles if v.id == uid), None)
        return (v.x, v.z) if v and v.state not in ("PARTI",) else None
