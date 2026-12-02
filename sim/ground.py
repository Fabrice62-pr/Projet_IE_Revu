"""Services au sol sur le réseau routier réel : pompiers, gardes forestiers, police, base avancée mobile.

Fourgons d'incendie (CCF, citerne de 4 000 L, 2 lances) : itinéraire le plus rapide jusqu'au point de la
route le plus proche du feu, établissement des lances (portée de 150 m), extinction cellule par
cellule (durée selon le combustible, eau consommée au débit des lances, cellules voisines mouillées),
repositionnement le long des routes quand le feu sort de portée, ravitaillement au point d'eau le plus
rapide d'accès (caserne ou plan d'eau accessible par la route).
Gardes forestiers : patrouille des pistes quand le danger d'incendie est élevé, observation du feu à
proximité (ils confirment un feu qu'ils voient) ; engagement sur un point à la demande.
Police : engagement sur un point (bouclage, circulation).
Base avancée mobile (BAM) : véhicule qui transporte des Éclaireurs et des Largueurs au plus près d'un
feu (entre 500 et 1 500 m), s'y installe et devient leur base (batteries, boules) et une station radio
(passerelle LoRa reliée au réseau 4G). Elle compense le faible rayon d'action des multirotors.

Les équipages sont visibles à pied (personnes du poste de commandement) quand ils sont déployés.
"""
from __future__ import annotations

import math

import numpy as np

from .world.fire import BURNING, BURNT
from .world.roads import Roads

KMH = 1 / 3.6
SPEEDS = {   # km/h par classe de voie
    "lourd": {"principale": 70, "secondaire": 55, "tertiaire": 45, "urbaine": 30, "piste": 20},
    "leger": {"principale": 80, "secondaire": 65, "tertiaire": 55, "urbaine": 35, "piste": 30},
}
CODES = {"pompiers": ("FPT", "fire_truck", "lourd", "caserne"), "garde": ("GAR", "patrol", "leger", "maison_forestiere"),
         "police": ("POL", "patrol", "leger", "police"), "base_avancee": ("BAM", "mobile_base", "leger", "base_drones"),
         # acteurs civils et urgences (sim/civil.py, pilotés par leur propre contrôleur)
         "ambulance": ("AMB", "ambulance", "leger", None), "bucherons": ("GRU", "log_truck", "lourd", None),
         "braconniers": ("BRA", "poacher_van", "leger", None), "circulation": ("CAR", "car", "leger", None)}


class Vehicle:
    def __init__(self, uid: str, service: str, home: tuple[float, float], ground):
        self.id = uid
        self.service = service
        _, self.kind, weight, _ = CODES[service]
        self.speeds = {k: v * KMH for k, v in SPEEDS[weight].items()}
        self.g = ground
        self.ctl = None                                     # contrôleur (sinon : services au sol)
        self.home = home
        self.x, self.z = home
        self.heading = 0.0
        self.speed = 0.0
        self.state = "BASE"
        self.path: list[tuple[float, float, float]] = []    # (x, z, vitesse m/s pour atteindre ce point)
        self.purpose = ""
        self.dest: tuple[float, float] | None = None
        self.task: dict | None = None                       # mission : {"target", "incident"}
        self.crew_n = 0
        self.crew: list[tuple[float, float]] = []           # équipiers à pied (vides : à bord)
        self.timer = 0.0
        self.recheck = 0.0
        self.water = 0.0
        self.max_water = 0.0
        self.work: dict[tuple[int, int], float] = {}         # travail cumulé par cellule attaquée
        self.idle_since: float | None = None
        self.notes: set[str] = set()
        self.extinguished = 0                               # cellules éteintes (bilan)
        self.foot: tuple[float, float] | None = None        # position de l'équipe à pied (attaque guidée par drone)
        self.foot_since = 0.0

    @property
    def available(self) -> bool:
        return self.state in ("BASE", "PATROUILLE")

    def drive(self, x: float, z: float, purpose: str, t: float) -> bool:
        """Itinéraire jusqu'au point de la route le plus proche de (x, z). Faux si inaccessible."""
        roads = self.g.roads
        a = roads.nearest(self.x, self.z, self.g.main)
        # destination : le point de route le plus proche HORS du feu et atteignable (le plus proche du
        # feu peut être dans la zone en feu, que les itinéraires évitent)
        d = np.where(roads.comp == self.g.main, np.hypot(roads.x - x, roads.z - z), np.inf)
        res, tries = None, 0
        for b in np.argsort(d)[:80]:
            b = int(b)
            if roads._burning(b):
                continue
            res = roads.route(a, b, self.speeds)
            tries += 1
            if res is not None or tries >= 8:
                break
        if res is None:
            return False
        nodes, _ = res
        b = nodes[-1]
        self.path = [(*roads.pos(nodes[0]), 10 * KMH)]
        for u, v in zip(nodes, nodes[1:]):
            self.path.append((*roads.pos(v), self.speeds.get(roads.segment_class(u, v), 5.0)))
        self.purpose = purpose
        self.dest = roads.pos(b)
        self.state = {"retour": "RETOUR", "eau": "VERS_EAU"}.get(purpose, "ROUTE")
        self.crew = []
        self.recheck = 15.0
        return True

    def eta_s(self) -> float:
        t, px, pz = 0.0, self.x, self.z
        for x, z, v in self.path:
            t += math.hypot(x - px, z - pz) / max(v, 0.5)
            px, pz = x, z
        return t

    def _advance(self, dt: float) -> bool:
        """Avance le long de l'itinéraire. Vrai à l'arrivée."""
        left = dt
        while self.path and left > 0:
            x, z, v = self.path[0]
            d = math.hypot(x - self.x, z - self.z)
            step = v * left
            if d > 0.01:
                self.heading = math.atan2(z - self.z, x - self.x)
            if step >= d:
                self.x, self.z = x, z
                self.path.pop(0)
                left -= d / max(v, 0.1)
            else:
                self.x += (x - self.x) / d * step
                self.z += (z - self.z) / d * step
                left = 0
            self.speed = v
        if not self.path:
            self.speed = 0.0
            return True
        return False

    def step(self, dt: float, t: float) -> None:
        if self.path:
            self.recheck -= dt
            if self.recheck <= 0 and self.dest is not None:   # route coupée par le feu : nouvel itinéraire
                self.recheck = 15.0
                roads = self.g.roads
                ahead = [roads.nearest(px, pz) for px, pz, _ in self.path[:12]]
                if any(roads._burning(i) for i in ahead if i is not None):
                    dx, dz = self.dest
                    if not self.drive(dx, dz, self.purpose, t):
                        self.path = []
                        (self.ctl or self.g).on_arrival(self, t, blocked=True)
                        return
            if self._advance(dt):
                (self.ctl or self.g).on_arrival(self, t)
        else:
            (self.ctl or self.g).on_station(self, dt, t)


class Ground:
    def __init__(self, sim):
        self.sim = sim
        w = self.world = sim.world
        self.cfg = sim.cfg.get("services", {})
        self.roads = Roads(w)
        self.roads.fire_state = sim.fire.state
        sizes = np.bincount(self.roads.comp)
        self.main = int(np.argmax(sizes))                    # composante principale du réseau
        self.vehicles: list[Vehicle] = []
        for service, (prefix, _, _, place) in CODES.items():
            c = self.cfg.get(service, {})
            p = w.place(place) if place else None
            if p is None:
                continue
            hx, hz = w.frame.to_xz(p["lat"], p["lon"])
            if service == "base_avancee":                    # la base avancée part de la base drones (réglable)
                hx, hz = sim.fleet.base
            node = self.roads.nearest(hx, hz, self.main)
            hx, hz = self.roads.pos(node)                    # stationnés au bord de la route
            for i in range(int(c.get("vehicules", 0))):
                v = Vehicle(f"{prefix}-{i + 1}", service, (hx + 4 * i, hz), self)
                v.crew_n = int(c.get("equipage", 2))
                if service == "pompiers":
                    v.max_water = v.water = float(c.get("eau_l", 4000))
                self.vehicles.append(v)
        self.by_id = {v.id: v for v in self.vehicles}
        self.water_points = self._water_points()
        self._obs_acc = 0.0
        self._patrol_rng = np.random.default_rng(sim.seed + 7)

    def _water_points(self) -> list[tuple[str, float, float]]:
        """Ravitaillement : poteaux de la caserne, plans d'eau à moins de 150 m d'une route."""
        out = []
        cas = self.world.place("caserne")
        if cas:
            x, z = self.world.frame.to_xz(cas["lat"], cas["lon"])
            out.append(("caserne", x, z))
        for wp in self.world.places.get("points_eau", []):
            x, z = self.world.frame.to_xz(wp["lat"], wp["lon"])
            if self.roads.nearest(x, z, self.main, max_d=400) is not None:
                out.append((wp["nom"], x, z))
        return out

    # ------------------------------------------------------------- évolution
    def step(self, dt: float, t: float) -> None:
        for v in self.vehicles:
            v.step(dt, t)
        self._obs_acc += dt
        if self._obs_acc >= 4.0:
            self._observe(t)
            self._obs_acc = 0.0

    def _observe(self, t: float) -> None:
        """Les équipes au sol voient le feu autour d'elles (le PC en est informé par radio)."""
        fire, fleet, w = self.sim.fire, self.sim.fleet, self.world
        for v in self.vehicles:
            if v.state in ("BASE",):
                continue
            rad = int(float(self.cfg.get("vue_sol_m", 300)) / w.cell)
            if v.foot is not None:                           # équipe à pied : vue sous le couvert, 90 m
                fr, fc = w.rc(*v.foot)
                fleet.known[max(fr - 3, 0):fr + 4, max(fc - 3, 0):fc + 4] = fire.state[max(fr - 3, 0):fr + 4, max(fc - 3, 0):fc + 4]
            r0, c0 = w.rc(v.x, v.z)
            ra, ca = max(r0 - rad, 0), max(c0 - rad, 0)
            sub = fire.state[ra:r0 + rad + 1, ca:c0 + rad + 1]
            fleet.known[ra:r0 + rad + 1, ca:c0 + rad + 1] = sub
            if v.service == "garde" and (sub == BURNING).any():
                rr, cc = np.argwhere(sub == BURNING)[0]
                x, z = w.cell_center(int(rr) + ra, int(cc) + ca)
                fleet.ground_report(v.id, "garde", x, z, t)

    # ------------------------------------------------------------- arrivée, travail sur place
    def on_arrival(self, v: Vehicle, t: float, blocked: bool = False) -> None:
        if blocked:
            self._note(v, "bloque", "route coupée par le feu, pas d'itinéraire : arrêt sur place", t)
        p = v.purpose
        if p == "retour":
            v.state = "BASE"
            v.task = None
            v.crew = []
            v.work.clear()
            self.sim.emit("ground_unit_available", self._ev(v))
        elif p == "eau":
            v.state = "RAVITAILLEMENT"
            v.timer = float(self.cfg.get("pompiers", {}).get("remplissage_s", 360))
        elif p == "patrouille":
            v.state = "PATROUILLE"
            v.timer = 0.0
        elif p == "base_avancee":
            v.state = "INSTALLATION"
            v.timer = float(self.cfg.get("base_avancee", {}).get("installation_s", 180))
        else:                                              # mission sur un point (feu, bouclage...)
            v.state = "ATTAQUE" if v.service == "pompiers" else "SUR_PLACE"
            v.idle_since = None
            self.sim.emit("ground_unit_on_scene", self._ev(v))
            if v.service == "pompiers" and v.task:
                d = math.hypot(v.task["target"][0] - v.x, v.task["target"][1] - v.z)
                if v.task.get("mode") == "pied":
                    self._start_foot(v, t)
                else:
                    self._say(v, f"sur place, {d:.0f} m du feu visé ; établissement des lances.")

    def on_station(self, v: Vehicle, dt: float, t: float) -> None:
        if v.state == "ATTAQUE":
            self._attack(v, dt, t)
        elif v.state in ("MARCHE", "ATTAQUE_PIED", "RETOUR_PIED"):
            self._foot_step(v, dt, t)
        elif v.state == "SUR_PLACE":
            self._deploy_crew(v, v.task["target"] if v.task else (v.x, v.z), 40.0)
        elif v.state == "RAVITAILLEMENT":
            v.timer -= dt
            if v.timer <= 0:
                v.water = v.max_water
                self.sim.emit("fire_truck_refilled", self._ev(v))
                self._say(v, "citerne pleine, retour sur le feu." if v.task else "citerne pleine, retour à la caserne.")
                if v.task:
                    self._go_attack(v, t)
                else:
                    v.drive(*v.home, "retour", t)
        elif v.state == "PATROUILLE":
            self._patrol(v, t)
        elif v.state == "BASE" and v.service == "garde":
            danger = self.sim.weather.danger()
            if danger >= int(self.cfg.get("garde", {}).get("danger_min_patrouille", 2)):
                v.state = "PATROUILLE"
        elif v.state == "INSTALLATION":
            v.timer -= dt
            if v.timer <= 0:
                self._forward_ready(v, t)
        elif v.state == "RAPPEL":
            self._forward_pack(v, t)

    def _deploy_crew(self, v: Vehicle, target, reach: float) -> None:
        tx, tz = target
        d = max(1.0, math.hypot(tx - v.x, tz - v.z))
        k = min(1.0, reach / d)
        v.crew = [(v.x + (tx - v.x) * k + 3 * math.cos(i * 2.1), v.z + (tz - v.z) * k + 3 * math.sin(i * 2.1))
                  for i in range(v.crew_n)]

    # ------------------------------------------------------------- pompiers
    def _attack(self, v: Vehicle, dt: float, t: float) -> None:
        c = self.cfg.get("pompiers", {})
        reach = self.reach()
        lances = int(c.get("lances", 2))
        flow = float(c.get("debit_lance_l_min", 250)) / 60.0
        times = c.get("temps_extinction_s", {})
        fire, fleet, w = self.sim.fire, self.sim.fleet, self.world
        v.timer -= dt
        if v.timer > 0 and not v.work:                    # rien à portée : réévaluation toutes les 10 s
            return
        cells = self._burning_near(v.x, v.z, reach)
        if not cells:
            v.timer = 10.0
            v.crew = []
            v.work.clear()
            nxt = self._nearest_burning(v.x, v.z, 2500)
            if nxt is not None:
                # feu connu à proximité : on s'en rapproche par la route, sinon on l'attend sur la piste
                v.idle_since = None
                self._reposition(v, nxt, t)
            else:
                v.idle_since = v.idle_since or t
                if t - v.idle_since > float(c.get("attente_max_s", 600)):
                    self._say(v, "plus de feu à portée sur ce secteur, retour à la caserne.")
                    v.task = None
                    v.drive(*v.home, "retour", t)
            return
        targets = cells[:lances]
        self._attack_started(v, "lances")
        v.crew = []
        for (r, cc) in targets:
            x, z = w.cell_center(r, cc)
            v.crew += [(x + (v.x - x) * 0.25, z + (v.z - z) * 0.25), (x + (v.x - x) * 0.6, z + (v.z - z) * 0.6)]
            v.work[(r, cc)] = v.work.get((r, cc), 0.0) + dt
            need = float(times.get(str(int(w.fuel[r, cc])), 90))
            if v.work[(r, cc)] >= need:
                if fire.extinguish(r, cc, float(c.get("mouillage_s", 1200))):
                    fleet.known[max(r - 1, 0):r + 2, max(cc - 1, 0):cc + 2] = fire.state[max(r - 1, 0):r + 2, max(cc - 1, 0):cc + 2]
                    v.extinguished += 1
                v.work.pop((r, cc), None)
        v.water = max(0.0, v.water - flow * len(targets) * dt)
        if v.water <= 0:
            self.sim.emit("fire_truck_empty", self._ev(v))
            self._go_refill(v, t)

    def reach(self) -> float:
        """Portée d'attaque depuis le fourgon : longueur des tuyaux établis + portée du jet."""
        c = self.cfg.get("pompiers", {})
        return float(c.get("longueur_tuyaux_m", 300)) + float(c.get("portee_lance_m", 30))

    def _burning_near(self, x: float, z: float, radius: float) -> list[tuple[int, int]]:
        """Cellules en feu CONNUES (vues par l'équipe ou les drones) à portée, les plus proches d'abord."""
        w, known = self.world, self.sim.fleet.known
        k = int(radius / w.cell) + 1
        r0, c0 = w.rc(x, z)
        ra, ca = max(r0 - k, 0), max(c0 - k, 0)
        sub = known[ra:r0 + k + 1, ca:c0 + k + 1]
        rc = np.argwhere(sub == BURNING)
        if not len(rc):
            return []
        rr, cc = rc[:, 0] + ra, rc[:, 1] + ca
        d = np.hypot(w.x0 + (cc + 0.5) * w.cell - x, w.z0 + (rr + 0.5) * w.cell - z)
        order = np.argsort(d)
        return [(int(rr[i]), int(cc[i])) for i in order if d[i] <= radius]

    def _nearest_burning(self, x: float, z: float, radius: float):
        cells = self._burning_near(x, z, radius)
        return self.world.cell_center(*cells[0]) if cells else None

    def _reposition(self, v: Vehicle, target, t: float) -> bool:
        """Se rapproche du feu par la route ; faux si aucune route ne passe à portée de lance.
        Guidage par les drones : meilleur accès (route + marche), éventuellement attaque à pied."""
        if self.guided() and v.task is not None and t - getattr(v, "_plan_t", -1e9) >= 60.0:
            v._plan_t = t                                    # recalcul au plus une fois par minute
            plan = self.plan_attack(v, target)
            if plan is not None:
                v.task["mode"] = plan["mode"]
                if math.hypot(plan["pos"][0] - v.x, plan["pos"][1] - v.z) < 25:
                    if plan["mode"] == "pied":
                        self._start_foot(v, t)
                        return True
                    return False
                v.state = "ATTAQUE"
                if v.drive(*plan["pos"], "attaque", t):
                    self._say_plan(v, plan)
                    return True
        reach = self.reach()
        node = self.roads.nearest(target[0], target[1], self.main)
        nx, nz = self.roads.pos(node)
        if math.hypot(nx - target[0], nz - target[1]) > reach + 50:
            if "acces" not in v.notes:
                v.notes.add("acces")
                d = math.hypot(nx - target[0], nz - target[1])
                self.sim.emit("fire_truck_no_access", dict(self._ev(v), distance_m=round(d)))
                self._say(v, f"feu à {d:.0f} m de la piste la plus proche, au-delà de nos {reach:.0f} m d'établissement : "
                             f"attente sur la piste, attaque quand le front arrive à portée.", "haute")
            return False
        if math.hypot(nx - v.x, nz - v.z) < 20:
            return False
        v.state = "ATTAQUE"
        return v.drive(nx, nz, "attaque", t)

    def _go_attack(self, v: Vehicle, t: float) -> None:
        if self.guided():
            plan = self.plan_attack(v, v.task["target"])
            if plan is not None and v.drive(*plan["pos"], "attaque", t):
                v.task["mode"] = plan["mode"]
                self._say_plan(v, plan)
                return
        v.task.pop("mode", None)
        tgt = self._nearest_burning(*v.task["target"], 1500) or v.task["target"]
        if not v.drive(tgt[0], tgt[1], "attaque", t):
            self._say(v, "aucun itinéraire vers le feu.", "haute")

    # ------------------------------------------------------------- guidage des pompiers par les drones
    def guided(self) -> bool:
        return bool(self.cfg.get("pompiers", {}).get("guidage_drones", True))

    def _foot_cfg(self) -> dict:
        return self.cfg.get("pompiers", {}).get("attaque_pied", {})

    def _walk_speed(self, a, b) -> float:
        """Marche en forêt (règle de Tobler), m/s."""
        w = self.world
        d = max(1.0, math.hypot(b[0] - a[0], b[1] - a[1]))
        slope = (w.height_at(*b) - w.height_at(*a)) / d
        return float(self._foot_cfg().get("vitesse_ms", 0.7)) * math.exp(-3.5 * abs(slope + 0.05)) / math.exp(-0.175)

    def plan_attack(self, v: Vehicle, target) -> dict | None:
        """Point d'accès choisi par le PC sur la carte du feu tenue par les drones : parmi les points de route
        proches du feu, celui qui minimise route + établissement (lances, dans la longueur des tuyaux) ou
        route + marche guidée (attaque à pied, au-delà). None si rien d'atteignable."""
        roads, w = self.roads, self.world
        reach = self.reach()
        walk_max = float(self._foot_cfg().get("portee_m", 1500))
        cells = self._burning_near(target[0], target[1], 800)
        pts = np.array([w.cell_center(*rc) for rc in cells[:300]] or [tuple(target)], dtype=float)
        a = roads.nearest(v.x, v.z, self.main)
        times = roads.times_from(a, v.speeds)
        d_t = np.hypot(roads.x - target[0], roads.z - target[1])
        near = np.flatnonzero((roads.comp == self.main) & (d_t <= walk_max + reach + 300))
        cand = np.array([i for i in near if int(i) in times], dtype=int)
        if not len(cand):
            return None
        dd = np.hypot(roads.x[cand, None] - pts[None, :, 0], roads.z[cand, None] - pts[None, :, 1])
        j = np.argmin(dd, axis=1)
        dmin = dd[np.arange(len(cand)), j]
        best = None
        for i, d, k in zip(cand, dmin, j):
            node = (float(roads.x[i]), float(roads.z[i]))
            if d <= reach:
                mode, extra = "lance", d / 1.0 + 60.0                 # établissement des tuyaux (~1 m/s)
            elif d - 30.0 <= walk_max:
                aim = (float(pts[k, 0]), float(pts[k, 1]))
                mode, extra = "pied", 120.0 + (d - 30.0) / self._walk_speed(node, aim)
            else:
                continue
            total = times[int(i)] + extra
            if best is None or total < best["total"]:
                best = {"pos": node, "mode": mode, "total": total, "drive": times[int(i)], "dist": float(d)}
        return best

    def _say_plan(self, v: Vehicle, plan: dict) -> None:
        if plan["mode"] == "lance":
            self._say(v, f"guidé par les drones : accès à {plan['dist']:.0f} m du feu, {plan['drive'] / 60:.0f} min de route ; "
                         f"attaque aux lances.")
        else:
            self._say(v, f"guidé par les drones : feu à {plan['dist']:.0f} m de la piste la plus favorable "
                         f"({plan['drive'] / 60:.0f} min de route) ; attaque à pied guidée (outils, pulvérisateurs dorsaux).")

    def _attack_started(self, v: Vehicle, mode: str) -> None:
        """Première action sur le feu de ce véhicule pour cette mission (bilan : délai de première attaque)."""
        if "attaque" not in v.notes:
            v.notes.add("attaque")
            self.sim.emit("fire_attack_started", dict(self._ev(v), mode=mode))

    def _start_foot(self, v: Vehicle, t: float) -> None:
        v.foot = (v.x, v.z)
        v.foot_since = t
        v.state = "MARCHE"
        v.idle_since = None
        self._say(v, "équipe à pied, guidée par le drone vers le foyer.")

    def _foot_step(self, v: Vehicle, dt: float, t: float) -> None:
        """Équipe à pied : progression guidée vers la cellule en feu la plus proche, attaque (outils, eau dorsale :
        plus lente qu'aux lances), repli si le front devient trop important, retour au véhicule."""
        c = self.cfg.get("pompiers", {})
        foot = self._foot_cfg()
        w, fire, fleet = self.world, self.sim.fire, self.sim.fleet
        rad = float(foot.get("rayon_action_m", 40))
        fx, fz = v.foot
        if v.state == "RETOUR_PIED":
            tgt = (v.x, v.z)
        else:
            if t - v.foot_since > float(foot.get("duree_max_s", 5400)) or \
                    len(self._burning_near(fx, fz, 150)) > int(foot.get("repli_cellules", 25)):
                self._say(v, "équipe à pied : repli vers le véhicule (front trop important ou fin d'autonomie).")
                v.state = "RETOUR_PIED"
                return
            near = self._burning_near(fx, fz, rad)
            if near:
                v.state = "ATTAQUE_PIED"
                v.idle_since = None
                self._attack_started(v, "pied")
                times = c.get("temps_extinction_s", {})
                fac = float(foot.get("facteur_temps", 4))
                v.crew = []
                for (r, cc) in near[:max(1, v.crew_n // 2)]:          # un binôme par cellule
                    x, z = w.cell_center(r, cc)
                    v.crew += [(x + (fx - x) * 0.3, z + (fz - z) * 0.3), (x + (fx - x) * 0.5 + 2, z + (fz - z) * 0.5)]
                    v.work[(r, cc)] = v.work.get((r, cc), 0.0) + dt
                    if v.work[(r, cc)] >= float(times.get(str(int(w.fuel[r, cc])), 90)) * fac:
                        if fire.extinguish(r, cc, float(foot.get("mouillage_s", 600))):
                            fleet.known[max(r - 1, 0):r + 2, max(cc - 1, 0):cc + 2] = \
                                fire.state[max(r - 1, 0):r + 2, max(cc - 1, 0):cc + 2]
                            v.extinguished += 1
                        v.work.pop((r, cc), None)
                return
            tgt = self._nearest_burning(fx, fz, float(foot.get("portee_m", 1500)))
            if tgt is None:
                v.idle_since = v.idle_since or t
                if t - v.idle_since > 120:
                    v.state = "RETOUR_PIED"
                return
            v.state = "MARCHE"
        d = math.hypot(tgt[0] - fx, tgt[1] - fz)
        step = self._walk_speed((fx, fz), tgt) * dt
        if v.state == "RETOUR_PIED":
            if d <= step + 5:
                v.foot = None
                v.crew = []
                v.work.clear()
                if v.task:
                    v.task.pop("mode", None)
                    v.state = "ATTAQUE"                      # à bord : réévaluation (autre accès, retour...)
                    v.timer = 0.0
                else:                                        # rappelé pendant l'attaque à pied
                    v.drive(*v.home, "retour", t)
                return
            k = step / d
        else:
            k = min(1.0, step / max(d - rad * 0.5, 1e-6))
        v.foot = (fx + (tgt[0] - fx) * k, fz + (tgt[1] - fz) * k)
        v.crew = [(v.foot[0] + 3 * math.cos(i * 2.1), v.foot[1] + 3 * math.sin(i * 2.1)) for i in range(v.crew_n)]

    def _go_refill(self, v: Vehicle, t: float) -> None:
        best, best_t = None, math.inf
        a = self.roads.nearest(v.x, v.z, self.main)
        for name, x, z in self.water_points:
            b = self.roads.nearest(x, z, self.main)
            res = self.roads.route(a, b, v.speeds)
            if res and res[1] < best_t:
                best, best_t = (name, x, z), res[1]
        if best is None:
            self._say(v, "citerne vide et aucun point d'eau accessible.", "haute")
            return
        v.drive(best[1], best[2], "eau", t)
        self._say(v, f"citerne vide, ravitaillement : {best[0]} ({best_t / 60:.0f} min).")

    # ------------------------------------------------------------- gardes : patrouille des pistes
    def _patrol(self, v: Vehicle, t: float) -> None:
        if self.sim.weather.danger() < int(self.cfg.get("garde", {}).get("danger_min_patrouille", 2)):
            v.drive(*v.home, "retour", t)
            return
        roads = self.roads
        rad = float(self.cfg.get("garde", {}).get("rayon_patrouille_m", 6000))
        hx, hz = v.home
        cand = np.flatnonzero((roads.comp == self.main) & (np.hypot(roads.x - hx, roads.z - hz) < rad))
        for _ in range(10):
            i = int(cand[self._patrol_rng.integers(len(cand))])
            if any(cls == "piste" for _, _, cls in roads.adj[i]):
                if v.drive(*roads.pos(i), "patrouille", t):
                    v.state = "PATROUILLE"
                    return

    # ------------------------------------------------------------- base avancée mobile
    def deploy_forward_base(self, target, t: float, incident=None) -> Vehicle | None:
        v = next((u for u in self.vehicles if u.service == "base_avancee" and u.state == "BASE"), None)
        if v is None:
            return None
        c = self.cfg.get("base_avancee", {})
        fleet = self.sim.fleet
        load = []
        for role, n in c.get("capacite", {"eclaireur": 2, "largueur": 2}).items():
            cands = [d for d in fleet.drones if d.m.role == role and d.available and d.home == d.base_home
                     and getattr(d, "post", None) is None]
            load += cands[:int(n)]
        if not load:
            return None
        dmin, dmax = c.get("distance_feu_m", [500, 1500])
        roads = self.roads
        dist = np.hypot(roads.x - target[0], roads.z - target[1])
        cand = np.flatnonzero((roads.comp == self.main) & (dist >= dmin) & (dist <= dmax))
        if not len(cand):
            return None
        a = roads.nearest(v.x, v.z, self.main)
        best, best_t = None, math.inf
        for i in cand[np.argsort(dist[cand])][:40]:
            x, z = roads.pos(int(i))
            if self._burning_near(x, z, dmin * 0.8):
                continue
            res = roads.route(a, int(i), v.speeds)
            if res and res[1] < best_t:
                best, best_t = int(i), res[1]
        if best is None:
            return None
        v.task = {"target": tuple(target), "incident": incident}
        v.loaded = [d.id for d in load]
        for d in load:
            d.state = "TRANSPORT"
            d.carrier = v.id
        v.drive(*roads.pos(best), "base_avancee", t)
        self.sim.emit("forward_base_deploying", dict(self._ev(v), drones=", ".join(v.loaded), eta_min=round(best_t / 60, 1)))
        return v

    def _forward_ready(self, v: Vehicle, t: float) -> None:
        v.state = "DEPLOYEE"
        fleet = self.sim.fleet
        for k, did in enumerate(getattr(v, "loaded", [])):
            d = fleet.by_id[did]
            d.home = (v.x + 6 * (k - 1.5), v.z + 8)
            d.x, d.z = d.home
            d.y = self.world.height_at(*d.home)
            d.state = "IDLE"
            d.carrier = None
        self._deploy_crew(v, (v.x, v.z + 8), 0.0)
        tx, tz = v.task["target"]
        lat, lon = self.world.frame.to_latlon(v.x, v.z)
        self.sim.emit("forward_base_ready", dict(self._ev(v), drones=", ".join(v.loaded), latlon=f"{lat:.5f}, {lon:.5f}",
                                                 distance_feu_m=round(math.hypot(tx - v.x, tz - v.z))))

    def recall_forward_base(self, t: float, incident=None) -> list[Vehicle]:
        """Rappel des bases avancées (de l'incident donné seulement, s'il est précisé).
        En route : demi-tour, drones toujours à bord ; déployée : attend que ses drones soient posés."""
        out = []
        for v in self.vehicles:
            if v.service != "base_avancee" or not v.task:
                continue
            if incident is not None and v.task.get("incident") not in (None, incident):
                continue
            if v.state == "ROUTE":
                for did in getattr(v, "loaded", []):
                    self.sim.fleet.by_id[did].home = self.sim.fleet.by_id[did].base_home
                v.task = None
                v.drive(*v.home, "retour", t)
                self.sim.emit("forward_base_recalled", self._ev(v))
                out.append(v)
            elif v.state in ("DEPLOYEE", "INSTALLATION"):
                v.state = "RAPPEL"
                v.timer = 0.0
                out.append(v)
        return out

    def _forward_pack(self, v: Vehicle, t: float) -> None:
        """Rappel : attend que ses drones soient posés, les charge et rentre."""
        fleet = self.sim.fleet
        drones = [fleet.by_id[i] for i in getattr(v, "loaded", [])]
        if any(d.state not in ("IDLE", "TRANSPORT") for d in drones):
            return
        for d in drones:
            d.state = "TRANSPORT"
            d.carrier = v.id
            d.home = d.base_home
        v.crew = []
        v.task = None
        v.drive(*v.home, "retour", t)
        self.sim.emit("forward_base_recalled", self._ev(v))

    def carried(self) -> None:
        """Position des drones transportés (sur le plateau du véhicule)."""
        fleet = self.sim.fleet
        for d in fleet.drones:
            if d.state == "TRANSPORT" and getattr(d, "carrier", None):
                v = self.by_id[d.carrier]
                d.x, d.z = v.x, v.z
                d.y = self.world.height_at(v.x, v.z) + 1.5
                if v.state == "BASE":                     # retour à la base principale : déchargement
                    d.x, d.z = d.home
                    d.y = self.world.height_at(*d.home)
                    d.state = "IDLE"
                    d.carrier = None

    def stations(self) -> list[tuple[str, tuple[float, float, float]]]:
        """Bases avancées déployées : stations radio supplémentaires (LoRa + liaison 4G)."""
        return [(v.id, (v.x, self.world.height_at(v.x, v.z) + 4.0, v.z)) for v in self.vehicles
                if v.service == "base_avancee" and v.state in ("DEPLOYEE", "RAPPEL")]

    # ------------------------------------------------------------- engagement (règles et opérateur)
    def dispatch(self, service: str, target, count: int, t: float, incident=None, unit: str | None = None) -> list[Vehicle]:
        cands = [v for v in self.vehicles if v.service == service and (v.available if unit is None else v.id == unit)]
        cands.sort(key=lambda v: math.hypot(v.x - target[0], v.z - target[1]))
        out = []
        for v in cands[:max(1, count)]:
            v.task = {"target": tuple(target), "incident": incident}
            v.notes.clear()
            if service == "pompiers":
                self._go_attack(v, t)
                ok = bool(v.path)
            else:
                ok = v.drive(target[0], target[1], "mission", t)
            if ok:
                out.append(v)
                self.sim.emit("ground_unit_dispatched", dict(self._ev(v), eta_min=round(v.eta_s() / 60, 1)))
        return out

    def recall(self, service: str, t: float, unit: str = "all", incident=None, follow=None) -> list[Vehicle]:
        out = []
        for v in self.vehicles:
            if v.service != service or v.state in ("BASE", "RETOUR"):
                continue
            if follow and (v.task or {}).get("follow") != follow:
                continue
            if unit not in ("all", v.id) or (incident and (v.task or {}).get("incident") not in (incident, None)):
                continue
            v.task = None
            if v.foot is not None:                           # équipe à pied : elle rejoint d'abord le véhicule
                v.state = "RETOUR_PIED"
            else:
                v.drive(*v.home, "retour", t)
            out.append(v)
        return out

    # ------------------------------------------------------------- télémétrie
    def _ev(self, v: Vehicle) -> dict:
        return {"unit": v.id, "service": v.service, "kind": v.kind, "state": v.state,
                "incident": (v.task or {}).get("incident"), "water": round(v.water) if v.max_water else None,
                "position": [round(v.x, 1), round(self.world.height_at(v.x, v.z), 1), round(v.z, 1)]}

    def _say(self, v: Vehicle, text: str, priority: str = "normale") -> None:
        service = {"pompiers": "pompiers", "garde": "gardes", "police": "police", "base_avancee": "drones"}[v.service]
        self.sim.radio(v.id, "PC", service, text, priority)

    def _note(self, v: Vehicle, key: str, text: str, t: float) -> None:
        if key not in v.notes:
            v.notes.add(key)
            self._say(v, text, "haute")

    def near(self, x: float, z: float, radius: float) -> bool:
        return any(v.state in ("ATTAQUE", "SUR_PLACE") and math.hypot(v.x - x, v.z - z) < radius for v in self.vehicles)

    def units(self) -> list[dict]:
        out = []
        for v in self.vehicles:
            u = {"id": v.id, "kind": v.kind, "role": v.service, "state": v.state,
                 "x": round(v.x, 1), "y": round(self.world.height_at(v.x, v.z) + 1.5, 1), "z": round(v.z, 1),
                 "heading": int(round(math.degrees(v.heading))) % 360, "speed": round(v.speed, 1), "known": True,
                 "mission": (v.task or {}).get("incident") or ""}
            if v.kind == "patrol":
                u["service"] = v.service
            if v.max_water:
                u["water"], u["max_water"], u["payload_label"] = round(v.water), round(v.max_water), "Eau (L)"
                u["cells_out"] = v.extinguished
            if v.service == "base_avancee":
                u["drones"] = getattr(v, "loaded", [])
            if v.path:
                u["goal"] = [round(v.path[-1][0], 1), round(v.path[-1][1], 1)]
            if v.foot is not None:                           # équipe à pied (les vues embarquées la suivent)
                u["foot"] = [round(v.foot[0], 1), round(v.foot[1], 1)]
            look = self._looking_at(v)
            if look is not None:
                u["look"] = [round(look[0], 1), round(look[1], 1)]
            out.append(u)
        return out

    def _looking_at(self, v: Vehicle):
        """Point regardé par l'équipage à l'arrêt ou à pied : cellule attaquée, feu connu le plus proche, objectif."""
        if v.path or not v.task:
            return None
        if v.work:
            return self.world.cell_center(*next(iter(v.work)))
        x, z = v.foot or (v.x, v.z)
        return self._nearest_burning(x, z, 800) or v.task.get("target")

    def people(self) -> list[list]:
        kinds = {"pompiers": "pompier", "garde": "garde", "police": "policier", "base_avancee": "pompier"}
        out, pid = [], 1
        for v in self.vehicles:
            for x, z in v.crew:
                out.append([round(x, 1), round(z, 1), kinds[v.service], 1, pid])
                pid += 1
        return out

    def counts(self) -> dict:
        trucks = [v for v in self.vehicles if v.service == "pompiers"]
        bam = [v for v in self.vehicles if v.service == "base_avancee"]
        return {"available_fire_trucks": sum(v.available for v in trucks),
                "engaged_fire_trucks": sum(not v.available for v in trucks),
                "available_rangers": sum(v.available for v in self.vehicles if v.service == "garde"),
                "available_police": sum(v.available for v in self.vehicles if v.service == "police"),
                "forward_base_available": sum(v.state == "BASE" for v in bam),
                "forward_base_deployed": sum(v.state == "DEPLOYEE" for v in bam)}
