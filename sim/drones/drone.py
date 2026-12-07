"""Un drone : pilote automatique (interface proche de MAVLink), physique de vol et autonomie embarquée.

Tâches (ordres reçus de l'orchestrateur ou de l'opérateur) — équivalents ArduPilot entre parenthèses :
    patrol   quadrillage d'une zone (sim/patrol.py) ou circuit de points de passage en boucle   (AUTO)
    goto     aller à un point puis tenir la position            (GUIDED)
    observe  orbiter autour d'un point, caméra vers le centre    (GUIDED + ROI / LOITER)
    hold     stationnaire sur place                             (LOITER / BRAKE)
    drop     larguer la charge utile sur les points chauds       (GUIDED + servo)
    relay    rejoindre un point relais, s'y poser si possible     (GUIDED + LAND)
    return   retour base et atterrissage                         (RTL)

Autonomie embarquée (sans le poste de commandement, comme les failsafes d'ArduPilot) :
    - retour automatique quand l'énergie restante ne couvre plus le retour + 10 % de réserve ;
    - retour automatique si la liaison est perdue plus de `failsafe_s` secondes ;
    - retour (ou refus de décoller) si les rafales dépassent le vent maximal du modèle.
"""
from __future__ import annotations

import math

from .physics import Model, air_density, cold_factor

FLYING = {"STARTING", "TRANSIT", "PATROL", "OBSERVE", "ORBIT", "HOLD", "GOTO", "DROP", "RELAY",
          "RETURN_BASE", "LANDING"}
ON_GROUND = {"IDLE", "SWAP", "RELAY_LANDED"}


WP_RADIUS_FW = 30.0     # rayon d'acceptation d'un point de passage (m) : avion (ArduPlane WP_RADIUS), multirotor
WP_RADIUS_MR = 5.0


def _seg_len(seg) -> float:
    return math.hypot(seg[1][0] - seg[0][0], seg[1][1] - seg[0][1])


def _passed(a, b, x: float, z: float) -> bool:
    """Ligne d'arrivée du segment a -> b franchie (projection de la position au-delà de b)."""
    sx, sz = b[0] - a[0], b[1] - a[1]
    l2 = sx * sx + sz * sz
    return l2 > 1.0 and (x - a[0]) * sx + (z - a[1]) * sz >= l2


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def ground_speed(m: Model, rho: float, wx: float, wz: float, ux: float, uz: float) -> tuple[float, float]:
    """(vitesse sol, vitesse air) le long de la direction unitaire (ux, uz), vent (wx, wz) compris.
    Multirotor : vise la vitesse de croisière au sol, quitte à forcer jusqu'à v_max face au vent."""
    va = m.cruise_airspeed(rho)
    if not m.fixed_wing:
        va = min(m.v_max, math.hypot(m.v_cruise * ux - wx, m.v_cruise * uz - wz))
    dw = wx * ux + wz * uz
    disc = dw * dw - (wx * wx + wz * wz) + va * va
    gs = dw + math.sqrt(disc) if disc > 0 else 0.5
    if not m.fixed_wing:
        gs = min(gs, m.v_cruise)
    return max(0.5, gs), va


class Drone:
    def __init__(self, did: str, model: Model, home: tuple[float, float], world, rng, emit, swap_s: float = 120.0):
        self.id = did
        self.m = model
        self.world = world
        self.rng = rng
        self.emit = emit                      # emit(nom, données, radio=texte | None)
        self.home = home
        self.x, self.z = home
        self.y = world.height_at(*home)
        self.vx = self.vz = self.vy = 0.0
        self.psi = 0.0                        # cap air (rad, 0 = Est, sens horaire vers le Sud)
        self.course = 0.0
        self.capacity = model.energy_wh
        self.energy = model.energy_wh
        self.payload = model.payload_count
        self.state = "IDLE"
        self.task: dict | None = None
        self.manual = False
        self.connected = True
        self.lost_since: float | None = None
        self.failsafe = None                  # raison du dernier retour automatique
        self.swap_s = swap_s
        self.timer = 0.0
        self.wp = 0
        self.power_w = 0.0
        self.airspeed = 0.0
        self.distance_m = 0.0
        self.flight_s = 0.0
        self.cam_pitch: float | None = None   # inclinaison imposée par l'opérateur (None : celle du modèle)
        self.frame = None                     # dernière image thermique (°C)
        self.frame_t = -1.0
        self.frame_info: dict = {}            # boîtes détectées, vérité terrain et pose de la caméra de cette image
        self.last_known = None                # dernière position connue du poste de commandement
        self.relieved_by: str | None = None   # drone en route pour le relever (entraide, sim/v2v.py)
        self.drop_phase = ""

    # ------------------------------------------------------------- état
    @property
    def flying(self) -> bool:
        return self.state in FLYING

    @property
    def available(self) -> bool:
        """Disponible pour les règles du PC : au sol, batterie pleine, avec sa charge utile. L'entraide entre drones
        accepte aussi les drones en patrouille ou en retour (Mesh.free, sim/v2v.py)."""
        return not self.manual and self.state == "IDLE" and (not self.m.payload or self.payload > 0)

    @property
    def mass(self) -> float:
        return self.m.mass_empty + self.payload * self.m.payload_unit_kg

    @property
    def battery_pct(self) -> float:
        return max(0.0, 100.0 * self.energy / self.capacity) if self.capacity > 0 else 0.0

    def agl(self) -> float:
        return self.y - self.world.height_at(self.x, self.z)

    def assign(self, task: dict, t: float) -> None:
        """Nouvelle tâche. Au sol : décollage ; en vol : prise en compte immédiate."""
        self.task = dict(task, since=t)
        self.wp = 0
        self._orb = None
        self._start = (self.x, self.z)                   # début du premier segment d'une patrouille de zone
        self.drop_phase = ""
        if task["type"] == "return":
            if self.flying:
                self.state = "RETURN_BASE"
            return
        if self.state in ("IDLE", "RELAY_LANDED"):
            if self.state == "IDLE":
                self.capacity = self.m.energy_wh * cold_factor(self._temp)
                self.energy = min(self.energy, self.capacity)
            self.state = "STARTING"
            self.timer = 5.0 if not self.m.fixed_wing else 8.0
            self.emit("drone_takeoff", {"drone": self.id, "task": task["type"]}, None)
        elif self.flying and self.state not in ("STARTING", "LANDING"):
            self.state = self._task_state()

    def _task_state(self) -> str:
        k = (self.task or {}).get("type")
        return {"patrol": "PATROL", "goto": "GOTO", "observe": "OBSERVE", "orbit": "ORBIT", "hold": "HOLD",
                "drop": "DROP", "relay": "RELAY", "return": "RETURN_BASE"}.get(k, "HOLD")

    # ------------------------------------------------------------- pas de simulation
    _temp = 20.0
    hovering = False                                     # VTOL en vol stationnaire (sinon en avion)
    _orb = None                                          # orbite de guet en cours : [tâche, point, angle cumulé, cap précédent]
    _seg = None                                          # patrouille de zone : segment suivi (A, B), guidage le long de la ligne
    _start = None

    def step(self, dt: float, t: float, weather) -> None:
        self._temp = weather.temperature
        ext = getattr(self, "external", None)
        if ext is not None:                           # piloté par un autopilote réel / SITL (sim/mavlink_link.py)
            self.state = ext.state()
            if self.state == "IDLE" and self.task and self.task.get("type") == "return":
                self.task = None
            self.power_w = 0.0
            if self.flying:
                self.flight_s += dt
            return
        rho = air_density(self.y, weather.temperature)
        wx, wz = weather.wind_vector()
        if self.state in ("IDLE", "TRANSPORT"):
            self.energy = self.capacity                    # sur la base (ou dans la base avancée) : batterie chargée
            self.power_w = 0.0
            return
        if self.state == "SWAP":
            self.timer -= dt
            if self.timer <= 0:
                self.capacity = self.m.energy_wh * cold_factor(weather.temperature)
                self.energy = self.capacity
                if getattr(self, "reload_on_swap", True):   # poste automatique : pas de rechargement des boules
                    self.payload = self.m.payload_count
                self.failsafe = None
                if self.task and self.task.get("type") != "return":     # ordre reçu pendant l'échange
                    self.state = "STARTING"
                    self.timer = 5.0
                    self.emit("drone_takeoff", {"drone": self.id, "task": self.task["type"]}, None)
                else:
                    self.state = "IDLE"
                    self.emit("drone_ready", {"drone": self.id}, None)
            return
        if self.state == "RELAY_LANDED":
            self.power_w = self.m.landed_w
            self._drain(dt)
            if self.task is None or self.task.get("type") != "relay":
                self._takeoff_again()
            return

        self._autonomy(t, weather)
        if self.state == "STARTING":
            self._starting(dt, rho, wx, wz)
        elif self.state == "LANDING":
            self._landing(dt, rho, wx, wz)
        else:
            self._guidance(dt, t, rho, wx, wz)
        self.flight_s += dt
        self._drain(dt)

    def _drain(self, dt: float) -> None:
        self.energy = max(0.0, self.energy - self.power_w * dt / 3600.0)

    def _takeoff_again(self) -> None:
        self.state = "STARTING"
        self.timer = 3.0

    # ------------------------------------------------------------- autonomie embarquée
    def _autonomy(self, t: float, weather) -> None:
        if self.state in ("RETURN_BASE", "LANDING", "STARTING"):
            return
        # 1) énergie : retour + atterrissage + 10 % de réserve
        d_home = math.hypot(self.x - self.home[0], self.z - self.home[1])
        if self.energy < self.rtl_need_wh(weather):
            self._rtl(t, "batterie", f"batterie {self.battery_pct:.0f} % : retour automatique ({d_home / 1000:.1f} km de la base)")
            return
        # 2) vent moyen au-delà de la limite du modèle, ou rafales au-delà de 1,5 fois
        if weather.wind_speed > self.m.wind_max or weather.gust_now > 1.5 * self.m.wind_max:
            self._rtl(t, "vent", f"vent {weather.wind_speed:.0f} m/s, rafales {weather.gust_now:.0f} m/s "
                                 f"(limite {self.m.wind_max:.0f} m/s) : retour automatique")
            return
        # 3) liaison perdue (patrouille autonome : délai long, comme « continuer la mission »)
        limit = self._failsafe_patrol_s if self.state == "PATROL" else self._failsafe_s
        if not self.connected and self.lost_since is not None and t - self.lost_since > limit and not self.m.link_loss_continue:
            self._rtl(t, "liaison", f"liaison perdue depuis {t - self.lost_since:.0f} s : retour automatique")

    def rtl_need_wh(self, weather) -> float:
        """Énergie (Wh) sous laquelle le retour automatique se déclenche."""
        d_home = math.hypot(self.x - self.home[0], self.z - self.home[1])
        rho = air_density(self.y, weather.temperature)
        gs, va = self._home_speed(rho, weather)
        p_cruise = self.m.power(self.mass, va, rho)
        return (p_cruise * (d_home / gs + 90.0) / 3600.0 * 1.2 + 0.10 * self.capacity
                + self.m.land_hover_wh(self.mass, rho))                  # VTOL : atterrissage vertical

    _failsafe_s = 120.0
    _failsafe_patrol_s = 900.0

    def _home_speed(self, rho: float, weather) -> tuple[float, float]:
        """(vitesse sol, vitesse air) du retour base, vent compris."""
        d_home = math.hypot(self.x - self.home[0], self.z - self.home[1])
        wx, wz = weather.wind_vector()
        if d_home < 1:
            return self.m.cruise_airspeed(rho), self.m.cruise_airspeed(rho)
        return ground_speed(self.m, rho, wx, wz, (self.home[0] - self.x) / d_home, (self.home[1] - self.z) / d_home)

    def _rtl(self, t: float, reason: str, text: str) -> None:
        if self.failsafe == reason and self.state == "RETURN_BASE":
            return
        self.failsafe = reason
        self.task = {"type": "return", "since": t, "reason": reason}
        self.state = "RETURN_BASE"
        name = {"batterie": "battery_low", "vent": "flight_restricted", "liaison": "link_failsafe"}[reason]
        self.emit(name, {"drone": self.id, "reason": reason, "battery": round(self.battery_pct, 1)}, text)

    # ------------------------------------------------------------- phases
    def _starting(self, dt, rho, wx, wz) -> None:
        if self.timer > 0:                                # armement, vérifications pré-vol
            self.timer -= dt
            self.power_w = self.m.avionics_w
            return
        ground = self.world.height_at(self.x, self.z)
        if self.m.fixed_wing and not self.m.vtol:        # lancement à la main / catapulte, montée en route
            self.state = self._task_state()
            va = self.m.cruise_airspeed(rho)
            self.vx, self.vz = va * math.cos(self.psi) + wx, va * math.sin(self.psi) + wz
            self.y = ground + 5.0
            return
        self.vy = self.m.climb                           # multirotor, VTOL : montée verticale en stationnaire
        self.y += self.vy * dt
        self.power_w = self.m.power(self.mass, 0.0, rho, self.vy, hover=True)
        if self.y - ground >= 25.0:
            self.state = self._task_state()
            self.hovering = self.m.vtol                  # transition vers le vol en avion au premier pas de guidage

    def _landing(self, dt, rho, wx, wz) -> None:
        ground = self.world.height_at(self.x, self.z)
        relay_landing = self.task is not None and self.task.get("type") == "relay"
        if self.m.fixed_wing and not self.m.vtol:
            self.y = max(ground, self.y - self.m.descent * dt)
            self.power_w = self.m.avionics_w + 20.0
            self.x += self.vx * dt * 0.3
            self.z += self.vz * dt * 0.3
        else:
            self.vx = self.vz = 0.0
            self.vy = -self.m.descent
            self.y = max(ground, self.y + self.vy * dt)
            self.power_w = self.m.power(self.mass, 0.0, rho, hover=True) * 0.9
        if self.y - ground <= 0.2:
            self.vx = self.vz = self.vy = 0.0
            self.hovering = False
            if relay_landing:
                self.state = "RELAY_LANDED"
                self.emit("relay_landed", {"drone": self.id}, "posé en relais sur un point haut, moteurs coupés")
                return
            self.x, self.z = self.home
            self.y = ground
            self.state = "SWAP"
            self.timer = self.swap_s
            self.task = None
            self.emit("drone_landed", {"drone": self.id, "battery": round(self.battery_pct, 1)}, None)

    # ------------------------------------------------------------- guidage
    def _target(self, t: float):
        """(point visé, mode, rayon d'orbite, hauteur sol visée)."""
        task = self.task or {"type": "hold", "target": (self.x, self.z)}
        k = task["type"]
        agl = float(task.get("agl") or self.m.mission_agl)
        self._seg = None
        if self.state == "RETURN_BASE" or k == "return":
            return self.home, "land", 0.0, max(agl, 60.0)
        if k == "patrol":
            pts = task["points"]
            if task.get("zone"):                         # quadrillage : une seule fois (suite : sim/patrol.py)
                orbits = task.get("orbits") or ()        # plan de surveillance : orbite aux points de guet
                st = self._orb
                if st is not None and st[0] is task and st[1] == self.wp:   # orbite en cours (NAV_LOITER_TURNS)
                    st[2] += _wrap(self.course - st[3])
                    st[3] = self.course
                    if abs(st[2]) < 2 * math.pi * float(task.get("orbit_turns", 1.0)):
                        return pts[self.wp], "orbit", float(task.get("orbit_radius") or self.m.orbit_r), agl
                    self._orb = None
                    self.wp += 1
                # comme une mission AUTO d'ArduPilot : le drone suit le segment entre deux points (voir _guidance) et
                # passe au point suivant à moins de WP_RADIUS du point, ou quand il a franchi sa ligne d'arrivée
                # (perpendiculaire au segment sur le point) ; orbite de guet : commencée en arrivant sur le cercle
                r_acc = WP_RADIUS_FW if self.m.fixed_wing else WP_RADIUS_MR
                start = self._start or (self.x, self.z)
                while self.wp < len(pts):
                    a, b = pts[self.wp - 1] if self.wp > 0 else start, pts[self.wp]
                    orb_r = float(task.get("orbit_radius") or self.m.orbit_r) if self.wp in orbits else 0.0
                    if math.hypot(b[0] - self.x, b[1] - self.z) >= max(r_acc, orb_r) and not _passed(a, b, self.x, self.z):
                        break
                    if self.wp in orbits:
                        self._orb = [task, self.wp, 0.0, self.course]
                        return pts[self.wp], "orbit", orb_r, agl
                    self.wp += 1
                i = min(self.wp, len(pts) - 1)
                self._seg = (pts[i - 1] if i > 0 else start, pts[i])
                return pts[i], "pass", 0.0, agl
            p = pts[self.wp % len(pts)]
            if math.hypot(p[0] - self.x, p[1] - self.z) < (120 if self.m.fixed_wing else 30):
                self.wp += 1
                p = pts[self.wp % len(pts)]
            return p, "pass", 0.0, agl
        tgt = tuple(task.get("target") or (self.x, self.z))
        if k in ("observe", "orbit"):
            return tgt, "orbit", float(task.get("radius") or self.m.orbit_r), agl
        if k == "drop":
            return tgt, "drop", 0.0, agl
        if k == "relay":
            return tgt, "relay", 0.0, agl
        if k == "hold":
            return tgt, "stop", 0.0, agl
        return tgt, "stop", 0.0, agl                     # goto

    def _guidance(self, dt: float, t: float, rho: float, wx: float, wz: float) -> None:
        (tx, tz), mode, radius, agl = self._target(t)
        dx, dz = tx - self.x, tz - self.z
        dist = math.hypot(dx, dz)

        # VTOL : vol stationnaire près de la base (atterrissage vertical) et au-dessus de la cible d'un largage ;
        # en avion partout ailleurs
        vtol = self.m.vtol
        hover = vtol and dist < self.m.transition_m and (
            mode == "land" or (mode == "drop" and self.payload > 0))

        # arrivées
        if mode == "land" and dist < (40 if self.m.fixed_wing and not vtol else 6):
            self.state = "LANDING"
            return
        if mode == "relay" and dist < 8 and not self.m.fixed_wing:
            if (self.task or {}).get("land"):                      # point dégagé d'où la vue est assurée au sol
                self.state = "LANDING"
                return
            mode = "stop"                                          # sinon : relais en vol stationnaire
        if mode == "drop":
            mode, agl = self._drop_logic(dist, t)
        if vtol and not hover and mode == "stop" and (self.task or {}).get("type") == "drop":
            mode = "pass"                                          # en avion jusqu'au point de transition
        if hover and mode == "land":
            mode = "stop"                                          # approche en stationnaire, freinage sur la base
        if vtol and self.hovering and not hover:                   # transition stationnaire -> avion
            self.psi = self.course
        self.hovering = hover
        if self.m.fixed_wing and not hover and mode in ("stop", "relay", "drop"):
            mode, radius = "orbit", max(self.m.orbit_r, 1.2 * self.m.turn_radius(self.m.cruise_airspeed(rho)))

        # course désirée
        if mode == "orbit":
            radius = max(radius, 1.2 * self.m.turn_radius(self.m.cruise_airspeed(rho)))
            theta = math.atan2(self.z - tz, self.x - tx)
            rr = math.hypot(self.x - tx, self.z - tz)
            chi = theta + math.pi / 2 + max(-1.2, min(1.2, 1.5 * (rr - radius) / max(radius, 1.0)))
        elif mode == "pass" and self._seg is not None and not hover and _seg_len(self._seg) > 1.0:
            # suivi de ligne (guidage L1 d'ArduPlane, simplifié) : cap du segment, corrigé vers la ligne selon l'écart
            (ax, az), (bx, bz) = self._seg
            sl = _seg_len(self._seg)
            ux, uz = (bx - ax) / sl, (bz - az) / sl
            e = -(self.x - ax) * uz + (self.z - az) * ux               # écart signé à la ligne (m)
            look = max(40.0, 1.5 * self.m.turn_radius(self.m.cruise_airspeed(rho))) if self.m.fixed_wing else 15.0
            chi = math.atan2(uz * look - ux * e, ux * look + uz * e)
        else:
            chi = math.atan2(dz, dx) if dist > 0.5 else self.course

        if self.m.fixed_wing and not hover:
            self._fly_fixed_wing(dt, rho, wx, wz, chi)
        else:
            vc = self.m.v_hover if hover else self.m.v_cruise
            if mode == "orbit":
                speed = min(vc * 0.6, 7.0)
            elif mode == "pass":
                speed = vc
            else:                                          # arrêt sur un point : freinage anticipé
                speed = min(vc, math.sqrt(2 * self.m.accel * dist) * 0.8)
            self._fly_multirotor(dt, rho, wx, wz, chi, speed, self.m.va_hover_max if hover else None)

        # altitude : suivi du relief (surface + canopée), avec anticipation
        look = self.world.height_at(self.x + self.vx * 8, self.z + self.vz * 8)
        surf = max(self.world.height_at(self.x, self.z), look)
        y_t = surf + min(agl, self.m.ceiling_agl)
        self.vy = max(-self.m.descent, min(self.m.climb, (y_t - self.y) * 0.5))
        self.y += self.vy * dt
        self.y = max(self.y, self.world.height_at(self.x, self.z) + 2.0)
        self.power_w = self.m.power(self.mass, self.airspeed, rho, self.vy, hover=hover)
        sp = math.hypot(self.vx, self.vz)
        if sp > 0.3:
            self.course = math.atan2(self.vz, self.vx)
        self.distance_m += sp * dt

    def _fly_multirotor(self, dt, rho, wx, wz, chi, speed, va_max=None) -> None:
        ux, uz = math.cos(chi), math.sin(chi)
        va_max = va_max or self.m.v_max
        # vitesse sol possible dans la direction voulue avec une vitesse air limitée
        dw = wx * ux + wz * uz
        disc = dw * dw - (wx * wx + wz * wz) + va_max * va_max
        s_max = dw + math.sqrt(disc) if disc > 0 else 0.0
        s = max(0.0, min(speed, s_max))
        tvx, tvz = ux * s, uz * s
        ax, az = tvx - self.vx, tvz - self.vz
        a = math.hypot(ax, az)
        lim = self.m.accel * dt
        if a > lim:
            ax, az = ax * lim / a, az * lim / a
        self.vx += ax
        self.vz += az
        self.x += self.vx * dt
        self.z += self.vz * dt
        self.airspeed = math.hypot(self.vx - wx, self.vz - wz)

    def _fly_fixed_wing(self, dt, rho, wx, wz, chi) -> None:
        va = self.m.cruise_airspeed(rho)
        w_perp = -wx * math.sin(chi) + wz * math.cos(chi)
        psi_d = chi - math.asin(max(-0.95, min(0.95, w_perp / va)))
        rate = 9.81 * math.tan(self.m.bank_max) / va
        self.psi += max(-rate * dt, min(rate * dt, _wrap(psi_d - self.psi)))
        self.vx = va * math.cos(self.psi) + wx
        self.vz = va * math.sin(self.psi) + wz
        self.x += self.vx * dt
        self.z += self.vz * dt
        self.airspeed = va

    # ------------------------------------------------------------- largage
    def _drop_logic(self, dist: float, t: float):
        """Approche, descente à la hauteur de largage au-dessus de la cible, largage, remontée."""
        task = self.task
        if self.payload <= 0:
            self.drop_phase = "vide"
            self._rtl_empty(t)
            return "stop", self.m.mission_agl
        if dist > 10:
            self.drop_phase = "approche"
            return "stop", self.m.mission_agl
        if self.agl() > self.m.drop_h + 1.5:
            self.drop_phase = "descente"
            return "drop_hover", self.m.drop_h
        if task.get("_released_at") is None or t - task["_released_at"] > 6.0:
            task["_released_at"] = t
            self.payload -= 1
            self.drop_phase = "largage"
            task["_on_release"](self)
        return "drop_hover", self.m.drop_h

    def _rtl_empty(self, t: float) -> None:
        self.task = {"type": "return", "since": t, "reason": "vide"}
        self.state = "RETURN_BASE"

    # ------------------------------------------------------------- télémétrie
    def camera_yaw(self) -> float:
        if self.task and self.task.get("type") in ("observe", "orbit") and self.task.get("target"):
            tx, tz = self.task["target"]
            return math.degrees(math.atan2(tz - self.z, tx - self.x))
        return math.degrees(self.course)

    def endurance_s(self, rho: float) -> float:
        p = self.power_w if self.flying and self.power_w > 0 else self.m.power(self.mass, self.m.cruise_airspeed(rho), rho)
        return max(0.0, (self.energy - 0.10 * self.capacity) / p * 3600.0)
