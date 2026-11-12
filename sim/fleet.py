"""Flotte de drones : création à la base, capteurs, radio, connaissance du feu par le poste de
commandement (PC), ordres de l'opérateur, et orchestration MINIMALE codée (phase 2) :

    - patrouille des Sentinelles dès que le danger d'incendie atteint le seuil ;
    - chaque alerte (fumée vue par une caméra, point chaud thermique) ouvre un incident F<n> ; les
      estimations successives de position sont fusionnées (moyenne pondérée par la précision) ;
    - un Éclaireur part confirmer (recherche en orbite, caméra thermique vers le centre) ;
    - feu confirmé et naissant (≤ seuil de cellules) : attaque par Largueurs (boules extinctrices) ;
      feu établi : signalé hors de portée des drones (services au sol : phase 5) ;
    - drone engagé hors liaison radio : un Relais est envoyé sur un point haut qui voit la station
      sol et le feu.

Cette logique sera remplacée par le moteur de règles (data/rules.json) en phase 3.
Le PC ne connaît du feu que ce que les caméras thermiques ont vu (couche « known »).
"""
from __future__ import annotations

import json
import math

import numpy as np

from .comms import Radio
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
        base = w.place("base_drones")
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
                d.pending = []          # détections gardées à bord en attendant la liaison
                self.drones.append(d)
                slot += 1
        self.by_id = {d.id: d for d in self.drones}
        self.radio = Radio(w, rcfg)
        self.thermal = {d.id: ThermalCamera(d.m.sensors["thermique"]) for d in self.drones if "thermique" in d.m.sensors}
        self.smoke = {d.id: SmokeCamera(d.m.sensors["camera"]) for d in self.drones if "camera" in d.m.sensors}
        self.known = sim.fire.base.copy()            # état du feu connu du PC
        self.incidents: list[dict] = []
        self._sensor_acc = 0.0
        self.plans = self._patrol_plans()
        self.focus: list[str] = []                   # drones regardés dans les dashboards (vidéo)
        self._relay_cache: dict[str, tuple] = {}

    # ------------------------------------------------------------- sorties
    def _emitter(self, name: str, data: dict, radio: str | None) -> None:
        d = self.by_id.get(data.get("drone", ""))
        if d is not None:
            data = dict(data, position=[round(d.x, 1), round(d.y, 1), round(d.z, 1)])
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
        for d in self.drones:
            d.step(dt, t, weather)
            if d.connected:
                d.last_known = (d.x, d.y, d.z, d.course, math.hypot(d.vx, d.vz))
        speed = self.sim.speed
        self.radio.period = max(2.0, 0.25 * speed)
        nodes = [{"id": d.id, "pos": (d.x, d.y + (1.5 if d.state == "RELAY_LANDED" else 0.0), d.z),
                  "relay": d.m.role == "relais", "gain": d.m.radio_gain,
                  "active": d.flying or d.state == "RELAY_LANDED"} for d in self.drones]
        if self.radio.step(dt, self.station, nodes):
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
                                      "liaison radio rétablie" + (f", {n} alerte(s) gardée(s) en mémoire transmise(s)" if n else ""))
                        for kind, det, _td in d.pending:
                            (self._on_hotspot if kind == "chaud" else self._on_smoke)(d, det, t)
                        d.pending = []
        self._sensor_acc += dt
        period = max(2.0, 0.25 * speed)
        if self._sensor_acc >= period:
            self._sensors(self._sensor_acc, t)
            self._orchestrate(t)
            self._sensor_acc = 0.0

    # ------------------------------------------------------------- capteurs
    def _sensors(self, dt: float, t: float) -> None:
        w, fire, weather, rng = self.world, self.sim.fire, self.sim.weather, self.sim.nrng
        plumes = plumes_from_fire(w, fire, weather) if fire.burning_count else []
        for d in self.drones:
            if not d.flying or d.state == "STARTING" or d.agl() < 15:
                continue
            pos = (d.x, d.y, d.z)
            cam = self.thermal.get(d.id)
            if cam is not None:
                pitch = d.cam_pitch if d.cam_pitch is not None else (d.task or {}).get("pitch")
                img, ground, _ = cam.render(w, fire.state, weather, pos, d.camera_yaw(), pitch, rng)
                d.frame, d.frame_t = img, t
                if d.connected:                       # ce que la caméra voit remonte au PC
                    xs, zs, ok = ground
                    near = ok & (np.hypot(xs - d.x, zs - d.z) < 1500)
                    if near.any():
                        c = ((xs[near] - w.x0) / w.cell).astype(int)
                        r = ((zs[near] - w.z0) / w.cell).astype(int)
                        self.known[r, c] = fire.state[r, c]
                det = cam.detect(img, ground, pos, weather, rng)
                if det:
                    self._report(d, "chaud", det, t)
            sc = self.smoke.get(d.id)
            if sc is not None and plumes:
                det = sc.detect(w, pos, d.camera_yaw(), plumes, weather, rng, dt)
                if det:
                    self._report(d, "fumee", det, t)

    def _report(self, d: Drone, kind: str, det: dict, t: float) -> None:
        """Alerte transmise au PC si la liaison radio existe, sinon gardée en mémoire à bord."""
        if d.connected:
            (self._on_hotspot if kind == "chaud" else self._on_smoke)(d, det, t)
        else:
            d.pending = (d.pending + [(kind, det, t)])[-5:]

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
            self.sim.emit("vision_smoke", {"drone": d.id, "incident": inc["id"], "position": [round(inc["x"], 1), round(y, 1), round(inc["z"], 1)],
                                           "bearing_deg": det["bearing_deg"], "distance_m": det["distance_m"],
                                           "precision_m": det["precision_m"], "confidence": det["confidence"]})
            self._say(d.id, f"fumée en vue, relèvement {det['bearing_deg']}°, environ {det['distance_m'] / 1000:.1f} km — "
                            f"position estimée {self._latlon(inc['x'], inc['z'])} (± {det['precision_m']} m). Alerte {inc['id']}.", "haute")
        elif not inc["confirmed"]:
            self._fuse(inc, det)

    def _on_hotspot(self, d: Drone, det: dict, t: float) -> None:
        inc = self._find(det["x"], det["z"], 600)
        y = round(self.world.height_at(det["x"], det["z"]), 1)
        pos = [round(det["x"], 1), y, round(det["z"], 1)]
        if inc is None:
            inc = self._new_incident(d, det, t, "thermique")
            self.sim.emit("vision_fire", {"drone": d.id, "incident": inc["id"], "position": pos, **{k: det[k] for k in ("temp_c", "pixels", "precision_m", "confidence")}})
            self._say(d.id, f"point chaud {det['temp_c']:.0f} °C à {det['distance_m']} m — {self._latlon(det['x'], det['z'])}. Alerte {inc['id']}.", "haute")
        inc["last_hot_t"] = t
        if det["precision_m"] <= 40 and det["distance_m"] <= 800 and not inc["confirmed"]:
            inc["confirmed"] = True
            inc["x"], inc["z"], inc["precision"] = det["x"], det["z"], det["precision_m"]
            inc["status"] = "confirme"
            inc["t_confirm"] = t
            cells = self._known_burning(inc)
            self.sim.emit("fire_detected", {"drone": d.id, "incident": inc["id"], "position": pos, "temp_c": det["temp_c"],
                                            "precision_m": det["precision_m"], "cells": cells, "delay_s": round(t - inc["t"], 1)})
            self._say(d.id, f"feu {inc['id']} CONFIRMÉ en thermique ({det['temp_c']:.0f} °C{', capteur saturé' if det['temp_c'] >= 299 else ''}) — "
                            f"{self._latlon(det['x'], det['z'])} ± {det['precision_m']:.0f} m, {cells} cellule(s) en feu.", "haute")
        elif inc["confirmed"] and det["precision_m"] < inc["precision"] * 1.5:
            inc["x"] = 0.8 * inc["x"] + 0.2 * det["x"]
            inc["z"] = 0.8 * inc["z"] + 0.2 * det["z"]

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

    # ------------------------------------------------------------- orchestration minimale
    def _available(self, role: str, x: float, z: float, loiter_s: float = 0.0) -> Drone | None:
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
        sx, sz = (d.x, d.z) if d.flying else self.base
        dist_out = math.hypot(x - sx, z - sz)
        dist_back = math.hypot(x - self.base[0], z - self.base[1])
        mass = d.mass
        e = 0.0
        for dist, (ax, az) in ((dist_out, (x - sx, z - sz)), (dist_back, (self.base[0] - x, self.base[1] - z))):
            if dist > 1:
                gs, va = ground_speed(d.m, rho, wx, wz, ax / dist, az / dist)
                e += d.m.power(mass, va, rho) * dist / gs
        loiter_v = d.m.cruise_airspeed(rho) if d.m.fixed_wing else math.hypot(wx, wz)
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

    def _orchestrate(self, t: float) -> None:
        o = self.ocfg
        weather = self.sim.weather
        # 1) patrouille des Sentinelles
        if o.get("patrouille_auto", True) and weather.danger() >= int(o.get("danger_min_patrouille", 2)):
            for k, d in enumerate([d for d in self.drones if d.m.role == "sentinelle"]):
                if d.available and weather.gust_now < d.m.wind_max:
                    d.assign({"type": "patrol", "points": self.plans[k % len(self.plans)], "agl": d.m.mission_agl}, t)
                    self._say("PC", f"{d.id} : décollage, patrouille du secteur {k + 1}.")
        # 2) incidents (les alertes non confirmées qui se recouvrent sont fusionnées)
        self._merge_incidents()
        for inc in self.incidents:
            if inc["status"] in CLOSED:
                continue
            self._incident(inc, t)

    def _merge_incidents(self) -> None:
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
                for did in [b["observer"], b["relay"], *b["droppers"]]:
                    d = self.by_id.get(did or "")
                    if d is not None and (d.task or {}).get("incident") == b["id"]:
                        d.task["incident"] = a["id"]
                        if did == b["observer"] and not a["observer"]:
                            a["observer"] = did
                        else:
                            self._release_drone(d, d.task.get("since", 0.0))

    def _release_drone(self, d: Drone, t: float) -> None:
        """Fin de mission : une Sentinelle reprend sa patrouille, les autres rentrent."""
        if d.m.role == "sentinelle" and d.flying:
            k = [s.id for s in self.drones if s.m.role == "sentinelle"].index(d.id)
            d.assign({"type": "patrol", "points": self.plans[k % len(self.plans)], "agl": d.m.mission_agl}, t)
        else:
            d.assign({"type": "return"}, t)

    def _engaged(self, inc: dict) -> list[Drone]:
        ids = [inc["observer"], inc["relay"], *inc["droppers"]]
        return [self.by_id[i] for i in ids if i and self.by_id[i].flying]

    def _incident(self, inc: dict, t: float) -> None:
        o = self.ocfg
        cells = self._known_burning(inc)
        inc["cells"] = cells
        # observateur (Éclaireur) : confirmation puis surveillance
        obs = self.by_id.get(inc["observer"] or "")
        if obs is None or obs.manual or obs.state in ("RETURN_BASE", "LANDING", "SWAP", "IDLE") or \
                (obs.task or {}).get("incident") != inc["id"]:
            loiter = float(o.get("temps_sur_zone_s", 300))
            nd = self._available("eclaireur", inc["x"], inc["z"], loiter)
            if nd is not None:
                inc["observer"] = nd.id
                obs = nd
                nd.assign(self._observe_task(inc, nd), t)
                self._say("PC", f"{nd.id} : décollez, {'surveillance' if inc['confirmed'] else 'confirmation'} de l'alerte {inc['id']} "
                                f"({math.hypot(inc['x'] - nd.x, inc['z'] - nd.z) / 1000:.1f} km).")
            else:
                sents = [d for d in self.drones if d.m.role == "sentinelle" and d.state == "PATROL" and not d.manual
                         and self.can_reach(d, inc["x"], inc["z"], 2 * loiter)]
                if sents:
                    nd = min(sents, key=lambda d: math.hypot(d.x - inc["x"], d.z - inc["z"]))
                    inc["observer"] = nd.id
                    obs = nd
                    nd.assign(self._observe_task(inc, nd), t)
                    dist = math.hypot(inc["x"] - self.base[0], inc["z"] - self.base[1]) / 1000
                    self._say("PC", f"{nd.id} : déroutement, {'surveillance' if inc['confirmed'] else 'confirmation'} de l'alerte "
                                    f"{inc['id']} ({dist:.1f} km de la base : hors du rayon d'action des Éclaireurs, "
                                    f"~{self.range_km('eclaireur', loiter):.1f} km).")
                else:
                    inc["observer"] = None
                    obs = None
        elif obs.task and (math.hypot(obs.task["target"][0] - inc["x"], obs.task["target"][1] - inc["z"]) > 40
                           or obs.task.get("searching") != (not inc["confirmed"])):
            obs.task.update(self._observe_task(inc, obs))  # cible affinée, fin de recherche (sans redécoller)
        if obs is not None and inc["on_scene_t"] is None and math.hypot(obs.x - inc["x"], obs.z - inc["z"]) < 500:
            inc["on_scene_t"] = t

        # alerte non confirmée : levée après 5 min sur zone sans point chaud
        if not inc["confirmed"]:
            if inc["on_scene_t"] is not None and t - inc["on_scene_t"] > float(o.get("levee_alerte_s", 300)):
                self._close(inc, t, "leve", f"alerte {inc['id']} levée : aucun point chaud trouvé sur zone.")
            return

        # feu établi : hors de portée des drones
        max_cells = int(o.get("largage_max_cellules", 8))
        if cells > max_cells and inc["status"] != "etabli":
            inc["status"] = "etabli"
            ha = cells * self.world.cell ** 2 / 10000
            self.sim.emit("fire_out_of_reach", {"incident": inc["id"], "cells": cells, "area_ha": round(ha, 1),
                                                "position": [round(inc["x"], 1), 0, round(inc["z"], 1)]})
            self._say("PC", f"feu {inc['id']} ÉTABLI ({cells} cellules, ~{ha:.1f} ha) : au-delà des moyens drones. "
                            f"Engagement des pompiers requis (services au sol : phase 5). Les drones restent en surveillance.", "haute")
            for did in inc["droppers"]:
                d = self.by_id[did]
                if d.flying and not d.manual:
                    d.assign({"type": "return"}, t)
            inc["droppers"] = []
        # attaque d'un feu naissant
        if inc["status"] in ("confirme", "attaque") and 0 < cells <= max_cells:
            inc["droppers"] = [i for i in inc["droppers"] if self.by_id[i].task and self.by_id[i].task.get("incident") == inc["id"]]
            while len(inc["droppers"]) < int(o.get("largueurs_par_feu", 2)):
                d = self._available("largueur", inc["x"], inc["z"], 150.0)
                if d is None:
                    if not inc["droppers"] and not inc.get("reach_warned") and \
                            any(x.m.role == "largueur" and x.available for x in self.drones):
                        inc["reach_warned"] = True
                        dist = math.hypot(inc["x"] - self.base[0], inc["z"] - self.base[1]) / 1000
                        self.sim.emit("fire_out_of_reach", {"incident": inc["id"], "reason": "distance", "distance_km": round(dist, 1),
                                                            "position": [round(inc["x"], 1), 0, round(inc["z"], 1)]})
                        self._say("PC", f"feu {inc['id']} à {dist:.1f} km de la base : hors du rayon d'action des Largueurs "
                                        f"(~{self.range_km('largueur', 150):.1f} km sans vent). Base avancée (véhicule) "
                                        f"ou pompiers requis — services au sol : phase 5.", "haute")
                    break
                tgt = self._nearest_known_burning(d.x, d.z, inc["x"], inc["z"]) or (inc["x"], inc["z"])
                d.assign(self._drop_task(inc, tgt), t)
                inc["droppers"].append(d.id)
                self._say("PC", f"{d.id} : attaque du foyer {inc['id']}, {d.payload} boule(s) extinctrice(s).")
            if inc["droppers"]:
                inc["status"] = "attaque"
        # mise à jour des cibles de largage
        for did in list(inc["droppers"]):
            d = self.by_id[did]
            if not d.task or d.task.get("type") != "drop":
                continue
            tx, tz = d.task["target"]
            r, c = self.world.rc(tx, tz)
            if self.known[r, c] != BURNING:
                tgt = self._nearest_known_burning(d.x, d.z, inc["x"], inc["z"])
                if tgt is None:
                    d.assign({"type": "return"}, t)
                else:
                    d.task["target"] = tgt
        # relais radio si un drone engagé est hors liaison
        lost = [d for d in self._engaged(inc) if not d.connected and d.lost_since is not None and t - d.lost_since > 8]
        rel = self.by_id.get(inc["relay"] or "")
        if lost and (rel is None or not (rel.flying or rel.state == "RELAY_LANDED")):
            self._send_relay(inc, lost[0], t)
        # extinction : aucune cellule en feu connue ET un observateur sur zone depuis le début du délai
        watching = obs is not None and obs.flying and math.hypot(obs.x - inc["x"], obs.z - inc["z"]) < 600
        if cells == 0 and watching:
            inc["clear_since"] = inc["clear_since"] or t
            if t - inc["clear_since"] > float(o.get("extinction_s", 90)):
                dur = t - inc["t"]
                self.sim.emit("fire_extinguished", {"incident": inc["id"], "duration_s": round(dur, 1),
                                                    "position": [round(inc["x"], 1), 0, round(inc["z"], 1)]})
                self._close(inc, t, "eteint", f"feu {inc['id']} éteint ({dur / 60:.0f} min après l'alerte). Retour des drones.")
        else:
            inc["clear_since"] = None if cells else inc["clear_since"]

    def _observe_task(self, inc: dict, d: Drone) -> dict:
        """Orbite d'observation ; en recherche (alerte imprécise), orbite plus large et plus haute.
        La caméra thermique est inclinée pour viser le centre de l'orbite."""
        searching = not inc["confirmed"]
        if d.m.fixed_wing:
            radius, agl = max(d.m.orbit_r, min(400.0, 0.5 * inc["precision"])), d.m.mission_agl
        elif searching:
            radius, agl = min(400.0, max(70.0, 0.5 * inc["precision"])), 110.0
        else:
            radius, agl = 90.0, 80.0
        pitch = -math.degrees(math.atan2(agl, radius))
        return {"type": "observe", "target": (inc["x"], inc["z"]), "radius": radius, "incident": inc["id"],
                "agl": agl, "pitch": pitch, "searching": searching}

    def _drop_task(self, inc: dict, tgt) -> dict:
        def on_release(d: Drone, inc=inc):
            self._release(d, inc)
        return {"type": "drop", "target": tgt, "incident": inc["id"], "_on_release": on_release}

    def _release(self, d: Drone, inc: dict) -> None:
        """Boule larguée : point d'impact (précision du largage), tentative d'extinction."""
        rng = self.sim.nrng
        ix = d.x + rng.normal(0, d.m.drop_precision)
        iz = d.z + rng.normal(0, d.m.drop_precision)
        r, c = self.world.rc(ix, iz)
        ok, age = self.sim.fire.suppress(r, c, d.m.payload["efficacite"], rng)
        if self.world.inside(r, c):
            self.known[r, c] = self.sim.fire.state[r, c]
        self.sim.emit("ball_dropped", {"drone": d.id, "incident": inc["id"], "success": ok,
                                       "fire_age_s": None if age is None else round(age),
                                       "position": [round(ix, 1), round(d.y - d.agl(), 1), round(iz, 1)]})
        if age is None:
            txt = "boule larguée hors foyer (cellule plus en feu)"
        elif ok:
            txt = f"boule larguée — foyer éteint (feu de {age / 60:.1f} min)"
        else:
            txt = f"boule larguée — sans effet suffisant (feu de {age / 60:.1f} min, trop développé)"
        self._say(d.id, f"{txt}. Reste {d.payload} boule(s).")

    def _send_relay(self, inc: dict, lost: Drone, t: float) -> None:
        rel = self._available("relais", lost.x, lost.z)
        if rel is None:
            return
        pt = self._relay_point(lost.x, lost.z, lost.y)
        rel.assign({"type": "relay", "target": pt, "incident": inc["id"], "agl": rel.m.mission_agl}, t)
        inc["relay"] = rel.id
        self.sim.emit("relay_deployed", {"drone": rel.id, "incident": inc["id"], "for": lost.id,
                                         "position": [round(pt[0], 1), round(self.world.height_at(*pt), 1), round(pt[1], 1)]})
        self._say("PC", f"{rel.id} : déploiement en relais radio pour {lost.id} ({self._latlon(*pt)}).")

    def _relay_point(self, x: float, z: float, y: float) -> tuple[float, float]:
        """Point haut voyant à la fois la station sol et le drone (recherche sur une grille de 150 m)."""
        w = self.world
        sx, sy, sz = self.station
        mx, mz = (sx + x) / 2, (sz + z) / 2
        span = max(1500.0, math.hypot(x - sx, z - sz) * 0.6)
        best, best_score = (mx, mz), -1e9
        step = 150.0
        for gx in np.arange(mx - span, mx + span + 1, step):
            for gz in np.arange(mz - span, mz + span + 1, step):
                r, c = w.rc(gx, gz)
                if not w.inside(r, c):
                    continue
                g = float(w.dem[r, c])
                h = g + 60.0
                if not line_of_sight(w, sx, sz, sy, gx, gz, h, step=w.cell * 2):
                    continue
                if not line_of_sight(w, gx, gz, h, x, z, y, step=w.cell * 2):
                    continue
                landable = w.landcover[r, c] in (20, 30, 40, 60)
                score = g + (80.0 if landable else 0.0) - 0.02 * math.hypot(gx - x, gz - z)
                if score > best_score:
                    best, best_score = (float(gx), float(gz)), score
        return best

    def _close(self, inc: dict, t: float, status: str, text: str) -> None:
        inc["status"] = status
        inc["t_end"] = t
        self._say("PC", text)
        for d in self._engaged(inc) + [self.by_id[i] for i in [inc["relay"]] if i]:
            if not d.manual and (d.task or {}).get("incident") == inc["id"]:
                self._release_drone(d, t)

    # ------------------------------------------------------------- ordres de l'opérateur
    def command(self, a: dict, t: float) -> str | None:
        """Ordre visant un drone. Retourne un texte de journal, ou None si l'ordre ne concerne pas la flotte."""
        kind = a.get("type")
        if kind == "release":
            targets = self.drones if a.get("drone") == "all" else [self.by_id.get(a.get("drone", ""))]
            for d in targets:
                if d is not None and d.manual:
                    d.manual = False
                    if d.flying and d.m.role != "sentinelle":
                        d.assign({"type": "return"}, t)
            return "Drone(s) rendu(s) à l'orchestrateur"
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
        d.manual = True
        if kind == "goto":
            d.assign({"type": "goto", "target": tgt, "agl": a.get("altitude")}, t)
        elif kind in ("orbit", "observe"):
            d.assign({"type": "observe", "target": tgt}, t)
        elif kind == "fight":
            if not d.m.payload or d.payload <= 0:
                d.manual = False
                return f"{d.id} : pas de charge utile à larguer"
            inc = self._find(tgt[0], tgt[1], 800) or self._new_incident(d, {"x": tgt[0], "z": tgt[1], "precision_m": 30}, t, "operateur")
            d.assign(self._drop_task(inc, tgt), t)
        elif kind in ("refill", "return_base"):
            d.assign({"type": "return"}, t)
        elif kind == "hold":
            d.assign({"type": "hold", "target": (d.x, d.z)}, t)
        elif kind == "patrol":
            if d.m.role == "sentinelle":
                k = [s.id for s in self.drones if s.m.role == "sentinelle"].index(d.id)
                pts = self.plans[k % len(self.plans)]
            else:
                cx, cz = (d.x, d.z) if d.flying else self.base
                pts = [(cx + 1000 * math.cos(a), cz + 1000 * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 7)[:-1]]
            d.assign({"type": "patrol", "points": pts}, t)
        elif kind == "track":
            d.manual = False
            return f"{d.id} : filature des braconniers disponible en phase 5"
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
                "mission": (d.task or {}).get("incident") or (d.task or {}).get("type") or "",
            }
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
                    p = d.task["points"][d.wp % len(d.task["points"])]
                    u["goal"] = [round(p[0], 1), round(p[1], 1)]
                elif d.state == "RETURN_BASE":
                    u["goal"] = [round(d.home[0], 1), round(d.home[1], 1)]
            out.append(u)
        return out

    def radio_state(self) -> dict:
        return {"station": [round(self.station[0], 1), round(self.station[2], 1)],
                "links": [[a, b, round(q, 2)] for a, b, q in self.radio.links]}

    def counts(self) -> dict:
        av = [d for d in self.drones if d.available]
        return {"available_action_drones": len(av),
                "drones_in_flight": sum(1 for d in self.drones if d.flying),
                "incidents_active": sum(1 for i in self.incidents if i["status"] not in CLOSED)}

    def incidents_state(self) -> list[dict]:
        out = []
        for i in self.incidents:
            out.append({"id": i["id"], "status": i["status"], "x": round(i["x"], 1), "z": round(i["z"], 1),
                        "precision": i["precision"], "confirmed": i["confirmed"], "cells": i.get("cells", 0),
                        "observer": i["observer"], "droppers": list(i["droppers"]), "relay": i["relay"]})
        return out
