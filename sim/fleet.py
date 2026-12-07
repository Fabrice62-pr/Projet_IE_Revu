"""Flotte de drones : création à la base, capteurs, radio, connaissance du feu par le poste de
commandement (PC), suivi de la situation et actions élémentaires.

La flotte PERÇOIT et EXÉCUTE ; les DÉCISIONS (qui part, où, quand) sont prises par le moteur de
règles (sim/orchestrator.py, data/sim/rules.json) à partir des événements qu'elle émet :

    vision_smoke, vision_fire   alerte (fumée vue par une caméra, point chaud thermique) : incident F<n>
                                (les estimations successives de position sont fusionnées)
    fire_detected               feu confirmé en thermique (position précise)
    incident_update             point de situation d'un incident (à chaque changement et périodiquement)
    fire_established            feu au-delà du seuil d'attaque par drones
    fire_extinguished, alert_lifted   fin d'incident
    drone_ready, drone_landed, battery_low, link_lost, link_restored, ...   événements des drones

Le PC ne connaît du feu que ce que les caméras thermiques ont vu (couche « known »).
"""
from __future__ import annotations

import json
import math

import numpy as np

from .comms import Radio
from .patrol import Patrols
from .v2v import Mesh
from .drones.drone import Drone, ground_speed
from .drones.physics import Model, air_density
from .drones.sensors import SmokeCamera, ThermalCamera, plumes_from_fire
from .world.fire import BURNING
from .world.terrain import line_of_sight
from .world.worldpack import ROOT

CLOSED = ("eteint", "leve", "fusionne")
PITCH = {"avant": -10.0, "oblique": -45.0, "verticale": -90.0}
DRONE_DIR = ROOT / "data" / "drones"


def load_models() -> dict[str, Model]:
    return {p.stem: Model(json.loads(p.read_text(encoding="utf-8"))) for p in sorted(DRONE_DIR.glob("*.json"))}


class Fleet:
    def __init__(self, sim):
        self.sim = sim
        self.world = w = sim.world
        cfg = sim.cfg
        self.fcfg = cfg.get("flotte", {})
        self.ocfg = cfg.get("orchestration", {})
        self.models = load_models()
        base = self.fcfg.get("base") or w.place("base_drones")   # « flotte.base » {lat, lon} : autre implantation
        bx, bz = w.frame.to_xz(base["lat"], base["lon"])
        self.base = (bx, bz)
        self.station = (bx, w.height_at(bx, bz) + float(self.fcfg.get("mat_station_m", 10)), bz)
        self.drones: list[Drone] = []
        slot = 0
        swap = float(self.fcfg.get("echange_batterie_s", 120))
        rcfg = cfg.get("radio", {})
        for mid, n in self.fcfg.get("composition", {"sentinelle": 2, "eclaireur": 4, "relais": 2, "largueur": 3}).items():
            m = self.models[mid]
            for i in range(int(n)):
                home = (bx - 25 + (slot % 6) * 10, bz - 8 + (slot // 6) * 14)
                d = Drone(f"{m.prefix}-{i + 1}", m, home, w, sim.nrng, self._emitter, swap)
                d._failsafe_s = float(rcfg.get("failsafe_s", 120))
                d._failsafe_patrol_s = float(rcfg.get("failsafe_patrouille_s", 900))
                d.base_home = home      # base principale (la base avancée mobile peut la déplacer)
                d.post = None           # poste de Largueurs (abri automatique), sinon base principale
                d.reload_on_swap = True # boules rechargées à l'atterrissage (personnel de la base)
                d.carrier = None
                d.pending = []          # détections gardées à bord en attendant la liaison
                self.drones.append(d)
                slot += 1
        self.posts = self._place_posts()
        self.by_id = {d.id: d for d in self.drones}
        self.radio = Radio(w, rcfg)
        self.mesh = Mesh(self, cfg.get("entraide", {}))   # communication et entraide entre drones
        self.thermal = {d.id: ThermalCamera(d.m.sensors["thermique"]) for d in self.drones if "thermique" in d.m.sensors}
        lat_on = bool(cfg.get("flotte", {}).get("cameras_laterales", True))   # caméras fumée latérales fixes
        self.smoke = {d.id: SmokeCamera(d.m.sensors["camera"],
                                        [c for c in d.m.sensors.values() if c.get("laterale")] if lat_on else None)
                      for d in self.drones if "camera" in d.m.sensors}
        self.known = sim.fire.base.copy()            # état du feu connu du PC
        self.known_t = np.full(self.known.shape, -1.0, np.float32)   # instant où la cellule a été vue en feu
        self.incidents: list[dict] = []
        self._sensor_acc = 0.0
        self.plans = self._patrol_plans() if self.fcfg.get("patrouille", "quadrillage") != "quadrillage" else []
        self.patrols = Patrols(self, cfg.get("quadrillage", {}))   # zones de patrouille quadrillées
        self.focus: list[str] = []                   # drones regardés dans les dashboards (vidéo)
        self._relay_cache: dict[str, tuple] = {}
        # code embarqué (onboard/) alimenté par les images simulées : {drone: (adresse, remplace la détection)}
        self.companions = {c["drone"]: (tuple((c["udp"].rsplit(":", 1)[0], int(c["udp"].rsplit(":", 1)[1]))),
                                        bool(c.get("remplace_detection", True)))
                           for c in cfg.get("compagnon", []) if c.get("actif", True) and c.get("drone") in self.by_id}
        if self.companions:
            import socket
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    # ------------------------------------------------------------- postes de Largueurs
    def _place_posts(self) -> list[dict]:
        """Postes de Largueurs : abris automatiques au bord des routes près des zones à risque
        (lieux « drone_post » du paquet monde, classés par tools/implantation.py). « flotte.postes_largueurs » :
        nombre de postes utilisés (les mieux classés) ou liste [{lat, lon, nom}]. Les derniers Largueurs de la
        composition y sont affectés ; les autres restent à la base (et partent avec la base avancée).
        Au poste : recharge de la batterie sur place (« poste_recharge_s »), pas de rechargement des boules."""
        w = self.world
        spec = self.fcfg.get("postes_largueurs", 0)
        if isinstance(spec, list):
            posts = [{"id": f"poste_{k}", "nom": p.get("nom", f"Poste Largueurs {k}"), "lat": p["lat"], "lon": p["lon"],
                      "portee_m": p.get("portee_m", 1200)} for k, p in enumerate(spec, 1)]
        else:
            posts = [p for p in w.places["lieux"] if p["type"] == "drone_post"][:int(spec)]
        per = int(self.fcfg.get("largueurs_par_poste", 1))
        recharge = float(self.fcfg.get("poste_recharge_s", 3600))
        lar = [d for d in self.drones if d.m.role == "largueur"]
        n = min(len(posts), len(lar) // max(per, 1))
        out = []
        for j, p in enumerate(posts[:n]):
            x, z = w.frame.to_xz(p["lat"], p["lon"])
            entry = {"id": p["id"], "nom": p["nom"], "x": x, "z": z, "portee_m": p.get("portee_m", 1200),
                     "station": (x, w.height_at(x, z) + 3.0, z), "drones": []}
            for k, d in enumerate(lar[len(lar) - (j + 1) * per:len(lar) - j * per]):
                d.home = d.base_home = (x + 4.0 * k, z)
                d.x, d.z = d.home
                d.y = w.height_at(*d.home)
                d.post = p["id"]
                d.reload_on_swap = False
                d.swap_s = recharge
                entry["drones"].append(d.id)
            out.append(entry)
        return out

    def map_places(self) -> list[dict]:
        """Postes de Largueurs actifs, pour les cartes (rayon d'action en pointillé)."""
        return [{"kind": "drone_post", "name": f"{p['nom']} ({', '.join(p['drones'])})", "center": [round(p["x"], 1), round(p["z"], 1)],
                 "radius": 10, "range": p["portee_m"]} for p in self.posts]

    def base_layout(self) -> dict:
        """Disposition de la base et des postes pour la vue 3D : plots d'atterrissage (un par drone, à sa place
        d'origine), mât de la station sol."""
        w = self.world
        pad = lambda d: [round(d.base_home[0], 1), round(d.base_home[1], 1), d.id, d.m.role]   # noqa: E731
        bx, bz = self.base
        return {
            "center": [round(bx, 1), round(bz, 1)],
            "mast_h": round(self.station[1] - w.height_at(bx, bz), 1),
            "pads": [pad(d) for d in self.drones if d.post is None],
            "posts": [{"name": p["nom"], "x": round(p["x"], 1), "z": round(p["z"], 1),
                       "pads": [pad(self.by_id[i]) for i in p["drones"]]} for p in self.posts],
        }

    # ------------------------------------------------------------- sorties
    def _emitter(self, name: str, data: dict, radio: str | None) -> None:
        d = self.by_id.get(data.get("drone", ""))
        if d is not None:
            data = dict(data, role=d.m.role, position=[round(d.x, 1), round(d.y, 1), round(d.z, 1)],
                        incident=(d.task or {}).get("incident") or data.get("incident"))
        self.sim.emit(name, data)
        if radio:
            self.sim.radio(data.get("drone", "drones"), "PC", "drones", radio,
                           "haute" if name in ("battery_low", "link_failsafe") else "normale")

    def _say(self, frm: str, text: str, priority: str = "normale") -> None:
        self.sim.radio(frm, "PC" if frm != "PC" else "drones", "drones", text, priority)

    def _latlon(self, x: float, z: float) -> str:
        lat, lon = self.world.frame.to_latlon(x, z)
        return f"{lat:.5f}, {lon:.5f}"

    # ------------------------------------------------------------- plans de patrouille
    def _patrol_plans(self) -> list[list[tuple[float, float]]]:
        """Circuits des Sentinelles quand le quadrillage (sim/patrol.py, par défaut) est remplacé par un circuit fixe :
        « risque » ou « secteurs » (ancien plan, éventail autour de la base)."""
        if self.fcfg.get("patrouille", "risque") == "risque":
            plans = self._patrol_plans_risk()
            if plans:
                return plans
        return self._patrol_plans_sectors()

    def _patrol_plans_risk(self) -> list[list[tuple[float, float]]]:
        """Circuits au-dessus des zones à risque (sim/world/risk.py) : points de passage choisis pour couvrir le plus
        de risque à moins de « patrouille_vue_km » (fumée vue de près, relief moins gênant), répartis entre les
        Sentinelles par secteurs angulaires de risque égal, chaque boucle ordonnée au plus court et limitée par
        l'autonomie (« patrouille_boucle_max_km », transit depuis la base compris)."""
        import itertools
        w = self.world
        sent = [d for d in self.drones if d.m.role == "sentinelle"]
        n = max(1, len(sent))
        bx, bz = self.base
        rmax = float(self.fcfg.get("patrouille_rayon_km", 11.0)) * 1000
        view = float(self.fcfg.get("patrouille_vue_km", 2.5)) * 1000
        per = int(self.fcfg.get("patrouille_points", 4))
        lmax = float(self.fcfg.get("patrouille_boucle_max_km", 40.0)) * 1000
        b = max(1, int(500 / w.cell))                                # blocs de 500 m
        R, C = w.rows // b, w.cols // b
        risk = w.risk[:R * b, :C * b].reshape(R, b, C, b).sum(axis=(1, 3)).astype(np.float64)
        cy, cx = np.mgrid[0:R, 0:C]
        X, Z = w.x0 + (cx + 0.5) * b * w.cell, w.z0 + (cy + 0.5) * b * w.cell
        risk[np.hypot(X - bx, Z - bz) > rmax] = 0.0
        m = 700.0
        inside = (X > w.x0 + m) & (X < w.x1 - m) & (Z > w.z0 + m) & (Z < w.z1 - m) & (np.hypot(X - bx, Z - bz) <= rmax)
        k = int(view // (b * w.cell))
        yy, xx = np.mgrid[-k:k + 1, -k:k + 1]
        ker = (np.hypot(xx, yy) * b * w.cell <= view).astype(np.float64)
        pts, rem = [], risk.copy()
        for _ in range(per * n):
            pad = np.pad(rem, k)
            cov = sum(ker[i, j] * pad[i:i + R, j:j + C] for i in range(2 * k + 1) for j in range(2 * k + 1) if ker[i, j])
            cov[~inside] = -1
            i = int(np.argmax(cov))
            if cov.flat[i] <= 0:
                break
            x, z = float(X.flat[i]), float(Z.flat[i])
            pts.append((x, z, float(cov.flat[i])))
            rem[np.hypot(X - x, Z - z) <= view] = 0.0
        if len(pts) < n:
            return []
        # secteurs angulaires autour de la base, de risque à peu près égal
        pts.sort(key=lambda p: math.atan2(p[1] - bz, p[0] - bx))
        tot = sum(p[2] for p in pts)
        groups, cur, acc = [], [], 0.0
        for p in pts:
            cur.append(p)
            acc += p[2]
            if acc >= tot * (len(groups) + 1) / n and len(groups) < n - 1:
                groups.append(cur)
                cur = []
        groups.append(cur)
        plans = []
        for g in groups:
            g = [(x, z) for x, z, _ in g] or [(bx, bz)]
            def length(order, g=g):
                loop = [g[i] for i in order]
                return (math.hypot(loop[0][0] - bx, loop[0][1] - bz)
                        + sum(math.hypot(a[0] - c[0], a[1] - c[1]) for a, c in zip(loop, loop[1:] + loop[:1])))
            while True:
                best = min(itertools.permutations(range(len(g))), key=length)
                if length(best) <= lmax or len(g) <= 1:
                    break
                g = g[:-1]                                           # boucle trop longue : un point de moins
            plans.append([g[i] for i in best])
        return plans

    def _patrol_plans_sectors(self) -> list[list[tuple[float, float]]]:
        w = self.world
        sent = [d for d in self.drones if d.m.role == "sentinelle"]
        n = max(1, len(sent))
        bx, bz = self.base
        forest = np.argwhere(w.fuel >= 4)
        fx, fz = w.cell_center(*forest.mean(axis=0).astype(int)) if len(forest) else (0.0, 0.0)
        a0 = math.atan2(fz - bz, fx - bx) - math.pi / n         # secteurs centrés sur la masse forestière
        m = 700.0
        plans = []
        for k in range(n):
            da = 2 * math.pi / n
            pts = []
            for r, f in ((2500, 0.1), (7500, 0.1), (8000, 0.5), (7500, 0.9), (2500, 0.9)):
                a = a0 + (k + f) * da
                x = min(max(bx + r * math.cos(a), w.x0 + m), w.x1 - m)
                z = min(max(bz + r * math.sin(a), w.z0 + m), w.z1 - m)
                pts.append((x, z))
            plans.append(pts)
        return plans

    # ------------------------------------------------------------- pas de simulation
    def step(self, dt: float, t: float) -> None:
        weather = self.sim.weather
        civil = getattr(self.sim, "civil", None)
        for d in self.drones:                         # filature : la cible suit le véhicule observé
            follow = (d.task or {}).get("follow")
            if follow and civil is not None:
                pos = civil.unit_position(follow)
                if pos is None:
                    d.task.pop("follow", None)
                    if not d.manual:
                        self.release_drone(d, t)
                else:
                    d.task["target"] = pos
        for d in self.drones:
            d.step(dt, t, weather)
            if d.connected:
                d.last_known = (d.x, d.y, d.z, d.course, math.hypot(d.vx, d.vz))
        speed = self.sim.speed
        self.radio.period = max(2.0, 0.25 * speed)
        nodes = [{"id": d.id, "pos": (d.x, d.y + (1.5 if d.state == "RELAY_LANDED" else 0.0), d.z),
                  "relay": d.m.role == "relais", "gain": d.m.radio_gain,
                  "active": d.flying or d.state == "RELAY_LANDED"} for d in self.drones]
        ground = getattr(self.sim, "ground", None)
        stations = [("PC", self.station)] + [(p["id"], p["station"]) for p in self.posts] + (ground.stations() if ground else [])
        if self.radio.step(dt, stations, nodes):
            for d in self.drones:
                ok = self.radio.connected.get(d.id, True)
                if ok != d.connected:
                    d.connected = ok
                    if not ok:
                        d.lost_since = t
                        self._emitter("link_lost", {"drone": d.id}, "liaison radio perdue (masquée par le relief)")
                    else:
                        d.lost_since = None
                        n = len(d.pending)
                        self._emitter("link_restored", {"drone": d.id},
                                      "liaison radio rétablie" + (", alertes gardées en mémoire transmises" if n else ""))
                        for kind, det, _td in d.pending:
                            (self._on_hotspot if kind == "chaud" else self._on_smoke)(d, det, t)
                        d.pending = []
        self.patrols.step(dt, t)
        self.mesh.step(dt, t, stations)
        self._sensor_acc += dt
        period = max(2.0, 0.25 * speed)
        if self._sensor_acc >= period:
            self._sensors(self._sensor_acc, t)
            self._situation(t)
            self._sensor_acc = 0.0

    # ------------------------------------------------------------- capteurs
    def _sensors(self, dt: float, t: float) -> None:
        w, fire, weather, rng = self.world, self.sim.fire, self.sim.weather, self.sim.nrng
        plumes = plumes_from_fire(w, fire, weather) if fire.burning_count else []
        hot = self._hot()
        judge = getattr(self.sim, "judge", None)
        for d in self.drones:
            if not d.flying or d.state == "STARTING" or d.agl() < 15:
                continue
            pos = (d.x, d.y, d.z)
            cam = self.thermal.get(d.id)
            if cam is not None:
                pitch = d.cam_pitch if d.cam_pitch is not None else (d.task or {}).get("pitch")
                img, ground, _ = cam.render(w, fire.state, weather, pos, d.camera_yaw(), pitch, rng,
                                            hot.array if hot else None, fire if hot else None)
                d.frame, d.frame_t = img, t
                d.frame_info = {"det": cam.boxes(img), "truth": cam.truth(w, fire.state, ground) if fire.burning_count else [],
                                "cam": {"x": round(d.x, 1), "y": round(d.y, 1), "z": round(d.z, 1), "yaw": round(d.camera_yaw(), 1),
                                        "pitch": round(float(cam.pitch if pitch is None else pitch), 1),
                                        "fov": [round(math.degrees(cam.fov_x), 1), round(math.degrees(cam.fov_y), 1)]}}
                if judge is not None:
                    judge.record(d, cam, ground, t)
                if d.connected:                       # ce que la caméra voit remonte au PC
                    xs, zs, ok = ground
                    near = ok & (np.hypot(xs - d.x, zs - d.z) < 1500)
                    if near.any():
                        c = ((xs[near] - w.x0) / w.cell).astype(int)
                        r = ((zs[near] - w.z0) / w.cell).astype(int)
                        self.known[r, c] = fire.state[r, c]
                comp = self.companions.get(d.id)
                if comp:
                    from onboard.sources import encode_frame
                    pitch = d.cam_pitch if d.cam_pitch is not None else (d.task or {}).get("pitch", cam.pitch)
                    self._udp.sendto(encode_frame(img, {"drone": d.id, "t": round(t, 1), "pitch": round(pitch, 1)}), comp[0])
                det = None if comp and comp[1] else cam.detect(img, ground, pos, weather, rng)
                if det:
                    self._report(d, "chaud", det, t)
            sc = self.smoke.get(d.id)
            if sc is not None and plumes:
                det = sc.detect(w, pos, sc.views(d.camera_yaw(), math.degrees(d.course)), plumes, weather, rng, dt)
                if det:
                    self._report(d, "fumee", det, t)

    def _report(self, d: Drone, kind: str, det: dict, t: float) -> None:
        """Alerte transmise au PC si la liaison radio existe ou si des voisins peuvent la relayer (sim/v2v.py),
        sinon gardée en mémoire à bord. Le drone demande ensuite l'aide dont il a besoin aux autres drones."""
        if kind == "chaud" and self._already_checked(d, det, t):
            return
        hop = not d.connected and self.mesh.on and self.mesh.route(d.id, "PC") is not None
        if d.connected or hop:
            if hop:
                self.mesh.relayed_alert(d, t)
                d.pending = [p for p in d.pending if p[0] != kind]
            (self._on_hotspot if kind == "chaud" else self._on_smoke)(d, det, t)
            self.mesh.on_detection(d, kind, det, t, True)
        else:
            self.mesh.on_detection(d, kind, det, t, False)
            d.pending = [p for p in d.pending if p[0] != kind] + [(kind, det, t)]   # la plus récente par type

    def _hot(self):
        """Sources chaudes simulées (feux de camp, barbecues, braises), si elles sont activées."""
        hot = getattr(self.sim, "hot", None)
        return hot if hot is not None and hot.on else None

    def _already_checked(self, d: Drone, det: dict, t: float, radius: float = 150.0, memory_s: float = 1800.0) -> bool:
        """Point chaud déjà vérifié depuis moins de 30 min (incident clos, braises ou feu de camp) et où aucune cellule
        en feu n'est connue : pas de nouvelle alerte."""
        if self._hot() is None or self._known_burning({"x": det["x"], "z": det["z"]}, 120.0):
            return False
        if self._find(det["x"], det["z"], 600) is not None or (d.task or {}).get("incident") and \
                (self.incident(d.task["incident"]) or {"status": "leve"})["status"] not in CLOSED:
            return False
        for i in self.incidents:
            if i["status"] in ("eteint", "leve") and t - i.get("t_end", -1e9) < memory_s and \
                    math.hypot(i["x"] - det["x"], i["z"] - det["z"]) <= radius + det["precision_m"]:
                return True
        return False

    def _find(self, x: float, z: float, radius: float, prec: float = 0.0) -> dict | None:
        """Incident actif compatible avec une détection (distance ≤ rayon, ou ≤ somme des imprécisions)."""
        best, bd = None, float("inf")
        for inc in self.incidents:
            if inc["status"] in CLOSED:
                continue
            dd = math.hypot(inc["x"] - x, inc["z"] - z)
            if dd <= max(radius, inc["precision"] + prec) and dd < bd:
                best, bd = inc, dd
        return best

    def _new_incident(self, d: Drone, det: dict, t: float, kind: str) -> dict:
        inc = {"id": f"F{len(self.incidents) + 1}", "x": det["x"], "z": det["z"], "precision": det["precision_m"],
               "status": "signale", "t": t, "source": d.id, "kind": kind, "confirmed": False, "observer": None,
               "droppers": [], "relay": None, "on_scene_t": None, "clear_since": None, "w": 0.0, "wx": 0.0, "wz": 0.0}
        self.incidents.append(inc)
        return inc

    def _fuse(self, inc: dict, det: dict) -> None:
        wgt = 1.0 / max(det["precision_m"], 1.0) ** 2
        inc["w"] += wgt
        inc["wx"] += wgt * det["x"]
        inc["wz"] += wgt * det["z"]
        inc["x"], inc["z"] = inc["wx"] / inc["w"], inc["wz"] / inc["w"]
        # erreurs de relèvement corrélées (points de vue voisins) : précision plafonnée à 150 m
        inc["precision"] = round(max(150.0, 1.0 / math.sqrt(inc["w"])), 1)

    def _on_smoke(self, d: Drone, det: dict, t: float) -> None:
        inc = self._find(det["x"], det["z"], 2500, det["precision_m"])
        if inc is None:
            inc = self._new_incident(d, det, t, "fumee")
            self._fuse(inc, det)
            y = self.world.height_at(inc["x"], inc["z"])
            self._say(d.id, f"fumée en vue, relèvement {det['bearing_deg']}°, environ {det['distance_m'] / 1000:.1f} km — "
                            f"position estimée {self._latlon(inc['x'], inc['z'])} (± {det['precision_m']} m). Alerte {inc['id']}.", "haute")
            self.sim.emit("vision_smoke", {"drone": d.id, "role": d.m.role, "incident": inc["id"], "latlon": self._latlon(inc["x"], inc["z"]),
                                           "distance_base_km": round(math.hypot(inc["x"] - self.base[0], inc["z"] - self.base[1]) / 1000, 1),
                                           "position": [round(inc["x"], 1), round(y, 1), round(inc["z"], 1)],
                                           "bearing_deg": det["bearing_deg"], "distance_m": det["distance_m"],
                                           "precision_m": det["precision_m"], "confidence": det["confidence"]})
        elif not inc["confirmed"]:
            self._fuse(inc, det)

    def _on_hotspot(self, d: Drone, det: dict, t: float) -> None:
        # drone envoyé chercher une alerte imprécise (fumée) : le point chaud trouvé dans sa zone de recherche
        # est le foyer de CETTE alerte, même loin de la position estimée
        mine = self.incident((d.task or {}).get("incident"))
        if mine is not None and mine["status"] not in CLOSED and \
                math.hypot(mine["x"] - det["x"], mine["z"] - det["z"]) <= max(1000.0, 2.0 * mine["precision"]):
            inc = mine
        else:
            inc = self._find(det["x"], det["z"], 600)
            if inc is None:     # foyer voisin d'un feu confirmé (rayon de fusion) : même feu, pas une rafale d'alertes
                inc = next((i for i in self.incidents if i["confirmed"] and i["status"] not in CLOSED
                            and math.hypot(i["x"] - det["x"], i["z"] - det["z"]) <= 1500.0), None)
        y = round(self.world.height_at(det["x"], det["z"]), 1)
        pos = [round(det["x"], 1), y, round(det["z"], 1)]
        if inc is None:
            inc = self._new_incident(d, det, t, "thermique")
            self._say(d.id, f"point chaud {det['temp_c']:.0f} °C à {det['distance_m']} m — {self._latlon(det['x'], det['z'])}. Alerte {inc['id']}.", "haute")
            self.sim.emit("vision_fire", {"drone": d.id, "role": d.m.role, "incident": inc["id"], "position": pos,
                                          "latlon": self._latlon(det["x"], det["z"]), **{k: det[k] for k in ("temp_c", "pixels", "precision_m", "confidence")}})
        inc["last_hot_t"] = t
        if det["precision_m"] <= 40 and det["distance_m"] <= 800 and not inc["confirmed"]:
            inc["confirmed"] = True
            inc["x"], inc["z"], inc["precision"] = det["x"], det["z"], det["precision_m"]
            inc["status"] = "confirme"
            inc["t_confirm"] = t
            judge = getattr(self.sim, "judge", None)       # YOLO connecté : le PC décide des moyens au sol (sim/judge.py)
            inc["sol"] = "yolo" if judge is not None and judge.active else "auto"
            cells = self._known_burning(inc)
            self._say(d.id, f"feu {inc['id']} CONFIRMÉ en thermique ({det['temp_c']:.0f} °C{', capteur saturé' if det['temp_c'] >= 299 else ''}) — "
                            f"{self._latlon(det['x'], det['z'])} ± {det['precision_m']:.0f} m, {cells} cellule(s) en feu.", "haute")
            self.sim.emit("fire_detected", {"drone": d.id, "role": d.m.role, "incident": inc["id"], "position": pos,
                                            "latlon": self._latlon(det["x"], det["z"]), "temp_c": det["temp_c"],
                                            "distance_base_km": round(math.hypot(det["x"] - self.base[0], det["z"] - self.base[1]) / 1000, 1),
                                            "precision_m": det["precision_m"], "cells": cells, "sol": inc["sol"], "delay_s": round(t - inc["t"], 1)})
        elif inc["confirmed"] and det["precision_m"] < inc["precision"] * 1.5:
            inc["x"] = 0.8 * inc["x"] + 0.2 * det["x"]
            inc["z"] = 0.8 * inc["z"] + 0.2 * det["z"]

    def ground_report(self, uid: str, service: str, x: float, z: float, t: float) -> None:
        """Feu vu par une équipe au sol : alerte confirmée directement (observation visuelle)."""
        inc = self._find(x, z, 600)
        if inc is not None and inc["confirmed"]:
            return
        if inc is None:
            inc = {"id": f"F{len(self.incidents) + 1}", "x": x, "z": z, "precision": 30.0, "status": "signale", "t": t,
                   "source": uid, "kind": "sol", "confirmed": False, "observer": None, "droppers": [], "relay": None,
                   "on_scene_t": None, "clear_since": None, "w": 0.0, "wx": 0.0, "wz": 0.0}
            self.incidents.append(inc)
        inc.update(confirmed=True, status="confirme", t_confirm=t, x=x, z=z, precision=30.0, sol="auto")   # vu par une équipe
        cells = self._known_burning(inc)
        self.sim.radio(uid, "PC", "gardes" if service == "garde" else "pompiers",
                       f"feu {inc['id']} vu au sol : {self._latlon(x, z)}, {cells} cellule(s) en feu.", "haute")
        self.sim.emit("fire_detected", {"drone": uid, "role": service, "incident": inc["id"],
                                        "position": [round(x, 1), round(self.world.height_at(x, z), 1), round(z, 1)],
                                        "latlon": self._latlon(x, z), "temp_c": None, "precision_m": 30.0, "cells": cells, "sol": "auto",
                                        "delay_s": 0.0, "distance_base_km": round(math.hypot(x - self.base[0], z - self.base[1]) / 1000, 1)})

    def _known_burning(self, inc: dict, radius: float = 500.0) -> int:
        w = self.world
        r0, c0 = w.rc(inc["x"], inc["z"])
        k = int(radius / w.cell)
        sub = self.known[max(r0 - k, 0):r0 + k + 1, max(c0 - k, 0):c0 + k + 1]
        return int((sub == BURNING).sum())

    def _nearest_known_burning(self, x: float, z: float, cx: float, cz: float, radius: float = 500.0):
        w = self.world
        r0, c0 = w.rc(cx, cz)
        k = int(radius / w.cell)
        ra, ca = max(r0 - k, 0), max(c0 - k, 0)
        sub = self.known[ra:r0 + k + 1, ca:c0 + k + 1]
        rc = np.argwhere(sub == BURNING)
        if not len(rc):
            return None
        rr, cc = rc[:, 0] + ra, rc[:, 1] + ca
        xs, zs = w.x0 + (cc + 0.5) * w.cell, w.z0 + (rr + 0.5) * w.cell
        i = int(np.argmin(np.hypot(xs - x, zs - z)))
        return float(xs[i]), float(zs[i])

    # ------------------------------------------------------------- portée
    def available(self, role: str, x: float, z: float, loiter_s: float = 0.0) -> Drone | None:
        """Drone disponible le plus proche CAPABLE d'aller en (x, z), d'y rester loiter_s et de revenir."""
        cands = [d for d in self.drones if d.m.role == role and d.available and self.can_reach(d, x, z, loiter_s)]
        if not cands:
            return None
        return min(cands, key=lambda d: math.hypot(d.x - x, d.z - z))

    def mission_energy_wh(self, d: Drone, x: float, z: float, loiter_s: float) -> float:
        """Énergie (Wh) d'une mission : décollage, aller, temps sur zone, retour à la base, atterrissage."""
        w = self.sim.weather
        rho = air_density(self.station[1], w.temperature)
        wx, wz = w.wind_vector()
        hx, hz = d.home                                  # base du drone (principale ou avancée)
        sx, sz = (d.x, d.z) if d.flying else (hx, hz)
        dist_out = math.hypot(x - sx, z - sz)
        dist_back = math.hypot(x - hx, z - hz)
        mass = d.mass
        e = 0.0
        for dist, (ax, az) in ((dist_out, (x - sx, z - sz)), (dist_back, (hx - x, hz - z))):
            if dist > 1:
                gs, va = ground_speed(d.m, rho, wx, wz, ax / dist, az / dist)
                e += d.m.power(mass, va, rho) * dist / gs
        loiter_v = d.m.cruise_airspeed(rho) if d.m.fixed_wing else math.hypot(wx, wz)
        if d.m.vtol:                                     # décollage et atterrissage verticaux ; largage en stationnaire
            hov = d.m.power(mass, 0.0, rho, hover=True)
            drop = loiter_s if d.m.role == "largueur" else 0.0
            e += d.m.power(mass, loiter_v, rho) * (loiter_s - drop) + hov * (drop + (0 if d.flying else 30) + 50)
        else:
            e += d.m.power(mass, loiter_v, rho) * (loiter_s + (0 if d.flying else 60) + 60)
        return e / 3600.0 * 1.15

    def can_reach(self, d: Drone, x: float, z: float, loiter_s: float) -> bool:
        budget = (d.energy if d.flying else d.capacity) - 0.10 * d.capacity
        return self.mission_energy_wh(d, x, z, loiter_s) <= budget

    def range_km(self, role: str, loiter_s: float) -> float:
        """Rayon d'action approximatif d'un rôle (sans vent), pour les messages au PC."""
        d = next((d for d in self.drones if d.m.role == role), None)
        if d is None:
            return 0.0
        rho = air_density(self.station[1], self.sim.weather.temperature)
        va = d.m.cruise_airspeed(rho)
        e = d.capacity * 0.9 / 1.15 * 3600 - d.m.power(d.mass, 0 if not d.m.fixed_wing else va, rho) * (loiter_s + 120)
        return max(0.0, e / d.m.power(d.mass, va, rho) * va / 2 / 1000)

    # ------------------------------------------------------------- situation (suivi des incidents)
    def _situation(self, t: float) -> None:
        kb = self.known == BURNING                   # âge des cellules en feu vues (visée des Largueurs)
        self.known_t[kb & (self.known_t < 0)] = t
        self.known_t[~kb] = -1.0
        self._merge_incidents(t)
        for inc in self.incidents:
            if inc["status"] not in CLOSED:
                self._incident(inc, t)

    def incident(self, iid) -> dict | None:
        return next((i for i in self.incidents if i["id"] == iid), None)

    def assigned(self, inc: dict, kind: str | None = None) -> list[Drone]:
        """Drones engagés sur l'incident (tâche « observe », « drop » ou « relay » qui le vise)."""
        out = []
        for d in self.drones:
            task = d.task or {}
            if task.get("incident") != inc["id"] or d.state in ("IDLE", "SWAP"):
                continue
            if kind is None or task.get("type") == kind:
                out.append(d)
        return out

    def _merge_incidents(self, t: float) -> None:
        act = [i for i in self.incidents if i["status"] not in CLOSED]
        for ia, a in enumerate(act):
            for b in act[ia + 1:]:
                if b["status"] in CLOSED or a["status"] in CLOSED or b["confirmed"]:
                    continue
                if math.hypot(a["x"] - b["x"], a["z"] - b["z"]) > max(1500.0, a["precision"] + b["precision"]):
                    continue
                if b["w"]:
                    a["w"] += b["w"]
                    a["wx"] += b["wx"]
                    a["wz"] += b["wz"]
                    if not a["confirmed"]:
                        a["x"], a["z"] = a["wx"] / a["w"], a["wz"] / a["w"]
                b["status"] = "fusionne"
                b["merged_into"] = a["id"]
                keep_observer = not self.assigned(a, "observe")
                for d in self.assigned(b):
                    if d.task.get("type") == "observe" and keep_observer:
                        d.task["incident"] = a["id"]
                        keep_observer = False
                    elif not d.manual:
                        self.release_drone(d, t)

    def _incident(self, inc: dict, t: float) -> None:
        o = self.ocfg
        cells = self._known_burning(inc)
        changed = cells != inc.get("cells")
        inc["cells"] = cells
        obs = self.assigned(inc, "observe")
        drops = self.assigned(inc, "drop")
        relays = self.assigned(inc, "relay")
        inc["observer"] = obs[0].id if obs else None
        inc["droppers"] = [d.id for d in drops]
        inc["relay"] = relays[0].id if relays else None
        for d in obs:                                   # cible affinée, fin de recherche (sans redécoller)
            if (d.task or {}).get("type") != "observe":
                continue
            if math.hypot(d.task["target"][0] - inc["x"], d.task["target"][1] - inc["z"]) > 40 or \
                    d.task.get("searching") != (not inc["confirmed"]):
                d.task.update(self.observe_task(inc, d))
        # Largueur en reconnaissance (caméra verticale, champ étroit) : orbites successives de 30, 90, 150 m...
        # autour du point signalé, jusqu'à la précision de l'alerte (balayage d'environ 60 m par tour)
        for d in obs:
            task = d.task or {}
            if d.m.role == "largueur" and task.get("type") == "observe" and task.get("searching"):
                t0 = task.setdefault("_t0", t)
                rings = int((max(90.0, min(400.0, inc["precision"])) - 30.0) // 60.0) + 1
                task["radius"] = 30.0 + 60.0 * (int((t - t0) // 75.0) % rings)
        # sur zone, pour la levée d'alerte : seulement les observateurs à grand champ (pas les Largueurs)
        wide = [d for d in obs if d.m.role != "largueur"]
        if wide and inc["on_scene_t"] is None and any(math.hypot(d.x - inc["x"], d.z - inc["z"]) < 500 for d in wide):
            inc["on_scene_t"] = t

        if not inc["confirmed"]:
            # alerte levée après un temps sur zone sans point chaud
            if inc["on_scene_t"] is not None and t - inc["on_scene_t"] > float(o.get("levee_alerte_s", 300)):
                self._close(inc, t, "leve", "alert_lifted")
                return
        else:
            seuil = int(o.get("seuil_feu_etabli_cellules", 8))
            if cells > seuil and inc["status"] != "etabli":
                inc["status"] = "etabli"
                changed = True
                self.sim.emit("fire_established", self.incident_event(inc, t))
            elif inc["status"] in ("confirme", "attaque"):
                st = "attaque" if drops else "confirme"
                changed |= st != inc["status"]
                inc["status"] = st
            # Largueur parti en reconnaissance sur une alerte non confirmée : il attaque dès que le foyer est confirmé
            if inc["status"] != "etabli" or self.braking:
                for d in obs:
                    if d.m.role == "largueur" and d.payload > 0 and (d.task or {}).get("type") == "observe":
                        d.assign(self.drop_task(inc, d), t)
                        self._say(d.id, f"foyer de {inc['id']} confirmé : attaque ({d.payload} boule(s)).")
                        drops.append(d)
                inc["droppers"] = [d.id for d in drops]
            # cibles de largage : cellule connue en feu la plus proche (visée tactique, à bord)
            for d in drops:
                # les règles déclenchées ci-dessus (fire_established...) ont pu changer la tâche du drone
                if (d.task or {}).get("type") != "drop" or (d.task or {}).get("incident") != inc["id"]:
                    continue
                tx, tz = d.task["target"]
                r, c = self.world.rc(tx, tz)
                if self.known[r, c] != BURNING:
                    tgt = self._drop_cell(inc, d) or self._nearest_known_burning(d.x, d.z, inc["x"], inc["z"])
                    if tgt is None:
                        d.assign({"type": "return", "incident": inc["id"]}, t)
                    else:
                        d.task["target"] = tgt
            # extinction : aucune cellule en feu connue ET un observateur sur zone pendant le délai
            ground = getattr(self.sim, "ground", None)
            watching = any(d.flying and math.hypot(d.x - inc["x"], d.z - inc["z"]) < 600 for d in obs) \
                or (ground is not None and ground.near(inc["x"], inc["z"], 600))
            if cells == 0 and watching:
                inc["clear_since"] = inc["clear_since"] or t
                if t - inc["clear_since"] > float(o.get("extinction_s", 90)):
                    self._close(inc, t, "eteint", "fire_extinguished")
                    return
            elif cells:
                inc["clear_since"] = None
        # point de situation : à chaque changement, et périodiquement (les règles peuvent réessayer)
        period = float(o.get("periode_suivi_s", 30))
        if changed or t - inc.get("last_update", -1e9) >= period:
            inc["last_update"] = t
            self.sim.emit("incident_update", self.incident_event(inc, t))

    @property
    def braking(self) -> bool:
        """Feu établi : les Largueurs continuent d'attaquer la tête du feu pour le ralentir (sinon : rappel)."""
        return bool(self.ocfg.get("freinage", True))

    def droppers_wanted(self, inc: dict) -> int:
        """Largueurs à faire converger selon la taille connue du feu (les plus proches capables d'y aller)."""
        o = self.ocfg
        cells = inc.get("cells", 0)
        if not inc["confirmed"]:
            return int(o.get("largueurs_alerte", 2))            # départ réflexe, confirmation sur place
        if inc["status"] == "etabli":
            return int(o.get("largueurs_feu_etabli", 6)) if self.braking else 0
        if cells == 0:
            return 0
        full = int(o.get("largueurs_par_feu", 4))
        return min(full, 2) if cells <= 2 else full

    def incident_event(self, inc: dict, t: float) -> dict:
        assigned = self.assigned(inc)
        engaged = sum(1 for d in assigned if d.m.role == "largueur" and (d.task or {}).get("type") in ("observe", "drop"))
        wanted = self.droppers_wanted(inc)
        unlinked = [d.id for d in assigned if not d.connected and d.lost_since is not None and t - d.lost_since > 8]
        return {
            "incident": inc["id"], "status": inc["status"], "confirmed": inc["confirmed"], "cells": inc.get("cells", 0),
            "sol": inc.get("sol", "auto"),
            "area_ha": round(inc.get("cells", 0) * self.world.cell ** 2 / 10000, 2),
            "position": [round(inc["x"], 1), round(self.world.height_at(inc["x"], inc["z"]), 1), round(inc["z"], 1)],
            "latlon": self._latlon(inc["x"], inc["z"]), "precision_m": inc["precision"],
            "distance_km": round(math.hypot(inc["x"] - self.base[0], inc["z"] - self.base[1]) / 1000, 1),
            "age_s": round(t - inc["t"]), "source": inc["source"],
            # demandes d'aide en cours entre drones comptées comme engagées : les règles n'envoient pas de doublon
            "observers": sum(1 for d in self.assigned(inc, "observe") if d.m.role != "largueur") + self.mesh.pending(inc, "confirmer"),
            "droppers": len(self.assigned(inc, "drop")) + self.mesh.pending(inc, "attaquer"),
            "relays": len(self.assigned(inc, "relay")) + self.mesh.pending(inc, "relayer"), "unlinked": len(unlinked),
            "unlinked_drone": unlinked[0] if unlinked else None,
            "largueurs_engages": engaged, "largueurs_voulus": wanted, "freinage": self.braking,
            "largueurs_manquants": max(0, wanted - engaged - self.mesh.pending(inc, "attaquer")),
            # Largueurs disponibles capables d'aller sur ce feu (1 min 30 sur zone) et de revenir à leur base
            "largueurs_a_portee": sum(1 for d in self.drones if d.m.role == "largueur" and d.available
                                      and self.can_reach(d, inc["x"], inc["z"], 90.0)),
        }

    def _close(self, inc: dict, t: float, status: str, event: str) -> None:
        inc["status"] = status
        inc["t_end"] = t
        self.sim.emit(event, dict(self.incident_event(inc, t), duration_s=round(t - inc["t"], 1),
                                  duration_min=round((t - inc["t"]) / 60, 1)))

    # ------------------------------------------------------------- actions (appelées par les règles)
    def observe_task(self, inc: dict | None, d: Drone, target=None) -> dict:
        """Orbite d'observation ; en recherche (alerte imprécise), orbite plus large et plus haute.
        La caméra thermique est inclinée pour viser le centre de l'orbite."""
        if inc is None:
            radius = d.m.orbit_r
            agl = d.m.mission_agl
            return {"type": "observe", "target": tuple(target), "radius": radius, "agl": agl,
                    "pitch": -math.degrees(math.atan2(agl, radius))}
        searching = not inc["confirmed"]
        if d.m.fixed_wing:
            radius, agl = max(d.m.orbit_r, min(400.0, 0.5 * inc["precision"])), d.m.mission_agl
        elif searching:
            radius, agl = min(400.0, max(70.0, 0.5 * inc["precision"])), 110.0
        else:
            radius, agl = 90.0, 80.0
        pitch = -math.degrees(math.atan2(agl, radius))
        if d.m.role == "largueur":
            # caméra thermique fixe, verticale (visée des points chauds) : orbite serrée au-dessus du point signalé,
            # champ au sol d'environ 100 x 60 m à 100 m de hauteur
            radius = min(200.0, max(30.0, 0.3 * inc["precision"])) if searching else 40.0
            agl, pitch = 100.0, -90.0
        return {"type": "observe", "target": (inc["x"], inc["z"]), "radius": radius, "incident": inc["id"],
                "agl": agl, "pitch": pitch, "searching": searching}

    def _drop_cell(self, inc: dict, d: Drone, radius: float = 400.0):
        """Visée tactique : la cellule en feu vue le plus récemment (la plus jeune, où une boule a le plus de chances
        d'éteindre) ; à égalité, la plus avancée sous le vent (tête du feu). Feu établi (freinage) : parmi les cellules
        vues depuis moins de 4 min, la plus avancée sous le vent, pour ralentir le front. Évite les cellules déjà visées
        par un autre Largueur du même incident. « flotte.visee_largueurs » = "proche" : ancienne visée (la plus proche)."""
        if self.fcfg.get("visee_largueurs", "jeune") == "proche":
            return None
        w = self.world
        head = inc["status"] == "etabli"
        r0, c0 = w.rc(inc["x"], inc["z"])
        k = int((2.0 * radius if head else radius) / w.cell)
        ra, ca = max(r0 - k, 0), max(c0 - k, 0)
        rc = np.argwhere(self.known[ra:r0 + k + 1, ca:c0 + k + 1] == BURNING)
        if not len(rc):
            return None
        rr, cc = rc[:, 0] + ra, rc[:, 1] + ca
        xs, zs = w.x0 + (cc + 0.5) * w.cell, w.z0 + (rr + 0.5) * w.cell
        taken = {tuple(o.task["target"]) for o in self.assigned(inc, "drop") if o is not d and o.task and o.task.get("target")}
        wx, wz = self.sim.weather.wind_vector()
        wn = math.hypot(wx, wz) or 1.0
        down = ((xs - xs.mean()) * wx + (zs - zs.mean()) * wz) / wn
        score = self.known_t[rr, cc] * 10.0 + down / 1000.0
        if head:
            young = self.sim.t - self.known_t[rr, cc] < 240.0
            score = np.where(young, 1e6 + down, score)
        for i in np.argsort(-score):
            p = (float(xs[i]), float(zs[i]))
            if p not in taken:
                return p
        return float(xs[int(np.argmax(score))]), float(zs[int(np.argmax(score))])

    def drop_task(self, inc: dict, d: Drone, target=None) -> dict:
        tx, tz = target if target is not None else (inc["x"], inc["z"])
        tgt = (self._drop_cell(inc, d) if target is None else None) or self._nearest_known_burning(d.x, d.z, tx, tz) or (tx, tz)

        def on_release(dr: Drone, inc=inc):
            self._release(dr, inc)
        return {"type": "drop", "target": tgt, "incident": inc["id"], "_on_release": on_release}

    def operator_incident(self, d: Drone, x: float, z: float, t: float) -> dict:
        return self._find(x, z, 800) or self._new_incident(d, {"x": x, "z": z, "precision_m": 30}, t, "operateur")

    def _release(self, d: Drone, inc: dict) -> None:
        """Boule larguée : point d'impact (précision du largage), tentative d'extinction."""
        rng = self.sim.nrng
        ix = d.x + rng.normal(0, d.m.drop_precision)
        iz = d.z + rng.normal(0, d.m.drop_precision)
        r, c = self.world.rc(ix, iz)
        ok, age = self.sim.fire.suppress(r, c, d.m.payload["efficacite"], rng)
        if self.world.inside(r, c):
            self.known[r, c] = self.sim.fire.state[r, c]
        self.sim.emit("ball_dropped", {"drone": d.id, "role": d.m.role, "incident": inc["id"], "success": ok,
                                       "fire_age_s": None if age is None else round(age), "payload_left": d.payload,
                                       "position": [round(ix, 1), round(d.y - d.agl(), 1), round(iz, 1)]})
        if age is None:
            txt = "boule larguée hors foyer (cellule plus en feu)"
        elif ok:
            txt = f"boule larguée — foyer éteint (feu de {age / 60:.1f} min)"
        else:
            txt = (f"boule larguée — sans effet suffisant (feu de {age / 60:.1f} min, trop développé)" if age >= 120 else
                   f"boule larguée — sans effet suffisant (foyer de {age / 60:.1f} min ; efficacité limitée dans ce combustible)")
        self._say(d.id, f"{txt}. Reste {d.payload} boule(s).")
        if d.payload > 0 and d.task and d.task.get("type") == "drop":    # boule suivante : cellule la plus jeune
            nxt = self._drop_cell(inc, d)
            if nxt is not None:
                d.task["target"] = nxt

    def relay_targets(self, d: Drone) -> list[tuple[float, float, float]]:
        """Points que le relais doit voir pour couvrir le drone : toute son orbite d'observation (centre et
        4 points du cercle, à sa hauteur de vol), sinon sa position actuelle."""
        task = d.task or {}
        if task.get("type") in ("observe", "orbit") and task.get("target"):
            cx, cz = task["target"]
            rad = float(task.get("radius") or d.m.orbit_r)
            agl = float(task.get("agl") or d.m.mission_agl)
            pts = [(cx, cz)] + [(cx + rad * math.cos(k * math.pi / 2), cz + rad * math.sin(k * math.pi / 2)) for k in range(4)]
            return [(px, pz, self.world.height_at(px, pz) + agl) for px, pz in pts]
        return [(d.x, d.z, d.y)]

    def relay_point(self, targets: list[tuple[float, float, float]], hover_agl: float = 100.0):
        """Point relais voyant la station sol et TOUS les points cibles (grille de 150 m). Posé (antenne à
        1,5 m, moteurs coupés) si le terrain est dégagé et que la vue est assurée au sol, sinon en vol
        stationnaire à hover_agl. Retourne (x, z, posé) ; à défaut, le point voyant le plus de cibles."""
        w = self.world
        sx, sy, sz = self.station
        cx = sum(p[0] for p in targets) / len(targets)
        cz = sum(p[1] for p in targets) / len(targets)
        mx, mz = (sx + cx) / 2, (sz + cz) / 2
        span = max(1500.0, math.hypot(cx - sx, cz - sz) * 0.6)
        best, best_score = (mx, mz, False), -1e9
        step = 150.0

        def sees(gx, gz, h) -> int:
            if not line_of_sight(w, sx, sz, sy, gx, gz, h, step=w.cell * 2):
                return -1
            return sum(line_of_sight(w, gx, gz, h, px, pz, py, step=w.cell * 2) for px, pz, py in targets)

        for gx in np.arange(mx - span, mx + span + 1, step):
            for gz in np.arange(mz - span, mz + span + 1, step):
                r, c = w.rc(gx, gz)
                if not w.inside(r, c):
                    continue
                g = float(w.dem[r, c])
                landed = False
                n = -1
                if w.landcover[r, c] in (20, 30, 40, 60):          # dégagé : essai posé d'abord
                    n = sees(gx, gz, g + 1.5)
                    landed = n == len(targets)
                if not landed:
                    n = sees(gx, gz, g + hover_agl)
                if n < 0:
                    continue
                score = 1000.0 * n + (150.0 if landed else 0.0) + 0.1 * g - 0.02 * math.hypot(gx - cx, gz - cz)
                if score > best_score:
                    best, best_score = (float(gx), float(gz), landed), score
        return best

    def patrol_task(self, d: Drone, center=None, radius: float = 1000.0, operator: bool = False) -> dict | None:
        """Tâche de patrouille : circuit du plan de surveillance validé (sim/coverage_exec.py), quadrillage
        (sim/patrol.py), ou circuit (centre imposé par une règle, ancien plan).
        None : batterie trop basse pour une nouvelle zone, ou drone gardé au sol (plan attendu, drone hors du plan)."""
        run = getattr(getattr(self.sim, "coverage", None), "run", None)
        if run is not None and center is None:
            if run.governs(d):
                return run.task(d)
            if run.holds(d) and not operator:
                return None
        if self.patrols.on and center is None:
            return self.patrols.patrol_task(d)
        return {"type": "patrol", "points": self.patrol_points(d, center, radius), "agl": d.m.mission_agl}

    def patrol_points(self, d: Drone, center=None, radius: float = 1000.0) -> list[tuple[float, float]]:
        if d.m.role == "sentinelle" and center is None and self.plans:
            k = [s.id for s in self.drones if s.m.role == "sentinelle"].index(d.id)
            return self.plans[k % len(self.plans)]
        cx, cz = center if center is not None else ((d.x, d.z) if d.flying else self.base)
        return [(cx + radius * math.cos(a), cz + radius * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 7)[:-1]]

    def release_drone(self, d: Drone, t: float) -> None:
        """Fin de mission : une Sentinelle (ou un drone du plan de surveillance) reprend sa patrouille, les autres rentrent."""
        run = getattr(getattr(self.sim, "coverage", None), "run", None)
        plan = run is not None and run.governs(d)
        task = self.patrol_task(d) if (d.m.role == "sentinelle" or plan) and d.flying else None
        d.assign(task or {"type": "return"}, t)

    # ------------------------------------------------------------- ordres de l'opérateur
    def command(self, a: dict, t: float) -> str | None:
        """Ordre visant un drone. Retourne un texte de journal, ou None si l'ordre ne concerne pas la flotte."""
        kind = a.get("type")
        if kind == "v2v_veto":                        # le PC annule une aide décidée entre drones
            return self.mesh.veto(str(a.get("request", "")), t)
        if kind == "grid_zone":                       # zone dessinée par l'opérateur : patrouille ou intervention
            return self.patrols.operator_zone(a, t)
        if kind == "zone_cancel":
            return self.patrols.cancel_zone(str(a.get("zone", "")), t)
        if kind == "release":
            targets = self.drones if a.get("drone") == "all" else [self.by_id.get(a.get("drone", ""))]
            for d in targets:
                if d is not None and d.manual:
                    d.manual = False
                    z = self.patrols.held(d)
                    if z is not None and z.kind == "manuel":   # zone dessinée : abandonnée, la patrouille normale reprend
                        self.patrols.cancel(d, t)
                        if d.flying:
                            self.release_drone(d, t)
                    elif d.flying and self.sim.coverage.run.governs(d):   # drone du plan : il reprend son circuit
                        self.release_drone(d, t)
                    elif d.flying and d.m.role != "sentinelle":
                        d.assign({"type": "return"}, t)
            return "Drone(s) rendu(s) à l'orchestrateur"
        if kind == "patrol" and a.get("drone") == "all":
            # toute la flotte au sol décolle en patrouille (contrôle manuel, comme le bouton « Patrouille » d'un drone) ;
            # on ne touche pas aux drones déjà en vol, transportés par la base avancée ou pilotés par un autopilote réel
            n = 0
            for d in self.drones:
                if d.flying or d.state == "TRANSPORT" or getattr(d, "external", None) is not None:
                    continue
                task = self.patrol_task(d, operator=True)
                if task is None:
                    continue
                d.manual = not task.get("plan")             # drone du plan : il suit son circuit, l'orchestrateur le garde
                d.assign(task, t)
                n += 1
            return f"Ordre de l'opérateur : {n} drone(s) décollent en patrouille" if n else "Tous les drones sont déjà en vol"
        d = self.by_id.get(a.get("drone", ""))
        if d is None:
            return None
        tgt = tuple(a["target"]) if isinstance(a.get("target"), (list, tuple)) else None
        if kind == "set_camera":
            if a.get("pitch") in PITCH:
                d.cam_pitch = PITCH[a["pitch"]]
            if a.get("mode") == "visible":
                return f"{d.id} : caméra visible non simulée (pas de rendu 3D) — image thermique MLX90640 affichée"
            return f"{d.id} : caméra {a.get('pitch', '')} {a.get('mode', '')}".strip()
        if kind == "patrol":
            task = self.patrol_task(d, operator=True)
            if task is None:
                return f"{d.id} : batterie trop basse pour une nouvelle zone de patrouille"
            d.manual = not task.get("plan")
            d.assign(task, t)
            return f"Ordre de l'opérateur : {d.id} → patrouille" + (f" (zone {task['zone']})" if task.get("zone") else "")
        if kind in ("goto", "orbit", "observe", "fight", "refill", "return_base", "hold", "track"):
            self.patrols.cancel(d, t)
        d.manual = True
        if kind == "goto":
            d.assign({"type": "goto", "target": tgt, "agl": a.get("altitude")}, t)
        elif kind in ("orbit", "observe"):
            d.assign(self.observe_task(None, d, tgt), t)
        elif kind == "fight":
            if not d.m.payload or d.payload <= 0:
                d.manual = False
                return f"{d.id} : pas de charge utile à larguer"
            inc = self.operator_incident(d, tgt[0], tgt[1], t)
            d.assign(self.drop_task(inc, d, tgt), t)
        elif kind in ("refill", "return_base"):
            d.assign({"type": "return"}, t)
        elif kind == "hold":
            d.assign({"type": "hold", "target": (d.x, d.z)}, t)
        elif kind == "track":
            civil = self.sim.civil
            van = next((v for v in civil.vehicles if v.service == "braconniers" and getattr(v, "group", None) == a.get("group")), None)
            if van is None:
                d.manual = False
                return f"{d.id} : groupe de braconniers introuvable"
            d.assign(dict(self.observe_task(None, d, (van.x, van.z)), follow=van.id, radius=150.0, agl=100.0), t)
        else:
            d.manual = False
            return None
        return f"Ordre de l'opérateur : {d.id} → {kind}"

    # ------------------------------------------------------------- télémétrie
    def units(self) -> list[dict]:
        weather = self.sim.weather
        out = []
        for d in self.drones:
            x, y, z = d.x, d.y, d.z
            course, speed = d.course, math.hypot(d.vx, d.vz)
            if not d.connected and d.last_known:                 # le PC ne voit que la dernière position reçue
                x, y, z, course, speed = d.last_known
            rho = air_density(y, weather.temperature)
            u = {
                "id": d.id, "kind": "drone", "role": d.m.role, "model": d.m.id, "model_name": d.m.name,
                "state": d.state, "x": round(x, 1), "y": round(y, 1), "z": round(z, 1),
                "heading": int(round(math.degrees(course))) % 360, "speed": round(speed, 1),
                "battery": round(d.battery_pct, 1), "alt": round(y - self.world.height_at(x, z), 1),
                "manual": d.manual, "known": True, "link": d.connected, "rssi": self.radio.rssi.get(d.id),
                "endurance_min": round(d.endurance_s(rho) / 60, 1), "power_w": round(d.power_w),
                "mission": (d.task or {}).get("incident") or (d.task or {}).get("zone") or (d.task or {}).get("type") or "",
                # visée réelle de la caméra (cap : 0 = Est, sens horaire ; inclinaison : négative vers le bas)
                "cam_yaw": round(d.camera_yaw(), 1), "cam_pitch": self._cam_pitch(d),
            }
            look = (d.task or {}).get("target") if (d.task or {}).get("type") in ("observe", "orbit", "drop") else None
            if look and d.flying:
                u["look"] = [round(look[0], 1), round(look[1], 1)]
            if self.mesh.on and self.mesh.airborne(d) and self.mesh.linked(d.id):
                u["neighbors"] = self.mesh.neighbors(d, self.sim.t)
                u["help"] = (d.task or {}).get("v2v")
            if d.m.payload:
                u["water"], u["max_water"], u["payload_label"] = d.payload, d.m.payload_count, "Boules"
            if d.failsafe:
                u["failsafe"] = d.failsafe
            if d.drop_phase and d.state == "DROP":
                u["drop_phase"] = d.drop_phase
            if d.flying and d.task:
                if d.task.get("target"):
                    u["goal"] = [round(d.task["target"][0], 1), round(d.task["target"][1], 1)]
                elif d.task.get("points"):
                    n = len(d.task["points"])
                    p = d.task["points"][min(d.wp, n - 1) if d.task.get("zone") else d.wp % n]
                    u["goal"] = [round(p[0], 1), round(p[1], 1)]
                elif d.state == "RETURN_BASE":
                    u["goal"] = [round(d.home[0], 1), round(d.home[1], 1)]
            out.append(u)
        return out

    def _cam_pitch(self, d: Drone) -> float:
        p = d.cam_pitch if d.cam_pitch is not None else (d.task or {}).get("pitch")
        cam = self.thermal.get(d.id)
        return round(float(p if p is not None else cam.pitch if cam is not None else -30.0), 1)

    def radio_state(self) -> dict:
        return {"station": [round(self.station[0], 1), round(self.station[2], 1)],
                "links": [[a, b, round(q, 2)] for a, b, q in self.radio.links],
                "mesh": self.mesh.state(self.sim.t)}

    def counts(self) -> dict:
        av = [d for d in self.drones if d.available]
        out = {"available_action_drones": len(av),
               "drones_in_flight": sum(1 for d in self.drones if d.flying),
               "incidents_active": sum(1 for i in self.incidents if i["status"] not in CLOSED)}
        for role in {d.m.role for d in self.drones}:
            out[f"available_{role}"] = sum(1 for d in av if d.m.role == role)
            out[f"flying_{role}"] = sum(1 for d in self.drones if d.m.role == role and d.flying)
        return out

    def incidents_state(self) -> list[dict]:
        out = []
        for i in self.incidents:
            out.append({"id": i["id"], "status": i["status"], "x": round(i["x"], 1), "z": round(i["z"], 1),
                        "precision": i["precision"], "confirmed": i["confirmed"], "cells": i.get("cells", 0),
                        "observer": i["observer"], "droppers": list(i["droppers"]), "relay": i["relay"],
                        **(self.sim.judge.state(i) if i["status"] not in CLOSED else {})})
        return out
