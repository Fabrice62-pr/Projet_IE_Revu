"""Export du plan de surveillance pour QGroundControl (planification de la surveillance, phase 4).

Une archive .zip : un fichier .plan (format QGroundControl, version 2) par drone et par sortie, c'est-à-dire par
batterie, pour le plan de jour et pour le plan de nuit ; un fichier par Relais (vol jusqu'à son point haut et
atterrissage) ; un résumé (resume.csv) et une notice (LISEZMOI.txt).

Autopilotes visés : ArduPilot (ArduPlane sur les Sentinelles, ArduCopter sur les Pixhawk des autres drones, cf.
data/drones/*.json « controleur_vol »). Chaque mission :
  décollage (hauteur relative au point de départ)
  -> changement de vitesse (vitesse de croisière du modèle)
  -> points de passage en hauteur au-dessus du terrain (MAV_FRAME_GLOBAL_TERRAIN_ALT, cadre 10)
  -> retour au point de départ (RTL)
Coordonnées WGS84, repère local de la simulation converti par world.frame.to_latlon.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import math
import zipfile

# MAVLink
CMD_WAYPOINT, CMD_RTL, CMD_LAND, CMD_TAKEOFF, CMD_CHANGE_SPEED = 16, 20, 21, 22, 178
CMD_LOITER_TURNS = 18
CMD_VTOL_TAKEOFF = 84
FRAME_MISSION, FRAME_RELATIVE, FRAME_TERRAIN = 2, 3, 10
AUTOPILOT_ARDUPILOT = 3
TYPE_FIXED_WING, TYPE_QUAD = 1, 2
# QGroundControl (QGroundControlQmlGlobal::AltMode)
ALT_MIXED, ALT_RELATIVE, ALT_TERRAIN = 0, 1, 4

MODES = {"day": "jour", "night": "nuit"}


class Mission:
    """Suite d'éléments d'une mission QGroundControl."""

    def __init__(self, frame, home: tuple[float, float], home_amsl: float, fixed: bool, cruise: float, vtol: bool = False):
        self.frame = frame
        self.vtol = vtol
        self.items: list[dict] = []
        self.home = frame.to_latlon(*home)
        self.home_amsl = home_amsl
        self.fixed = fixed
        self.cruise = cruise

    def _add(self, command: int, frame: int, params: list, alt_mode: int | None = None, alt: float | None = None) -> None:
        it = {"autoContinue": True, "command": command, "doJumpId": len(self.items) + 1, "frame": frame,
              "params": params, "type": "SimpleItem"}
        if alt_mode is not None:                                 # élément avec position : hauteur et cadre
            it.update(AMSLAltAboveTerrain=None, Altitude=alt, AltitudeMode=alt_mode)
        self.items.append(it)

    def takeoff(self, agl: float) -> None:
        lat, lon = self.home
        if self.vtol:                                             # QuadPlane : décollage vertical, puis transition
            self._add(CMD_VTOL_TAKEOFF, FRAME_RELATIVE, [0, 0, 0, None, round(lat, 7), round(lon, 7), agl], ALT_RELATIVE, agl)
            return
        pitch = 15.0 if self.fixed else 0.0                       # ArduPlane : assiette minimale de montée
        self._add(CMD_TAKEOFF, FRAME_RELATIVE, [pitch, 0, 0, None, round(lat, 7), round(lon, 7), agl], ALT_RELATIVE, agl)

    def speed(self) -> None:
        # ArduPlane : vitesse air (0) ; ArduCopter : vitesse sol (1)
        self._add(CMD_CHANGE_SPEED, FRAME_MISSION, [0 if self.fixed else 1, round(self.cruise, 1), -1, 0, 0, 0, 0])

    def waypoint(self, x: float, z: float, agl: float) -> None:
        lat, lon = self.frame.to_latlon(x, z)
        self._add(CMD_WAYPOINT, FRAME_TERRAIN, [0, 0, 0, None, round(lat, 7), round(lon, 7), agl], ALT_TERRAIN, agl)

    def loiter_turns(self, x: float, z: float, agl: float, radius: float, turns: float) -> None:
        """Orbite de « turns » tours sur le point (tour d'horizon de la caméra fumée) ; rayon > 0 : sens horaire ;
        param4 = 1 : sortie de l'orbite sur la tangente vers le point suivant (ArduPlane)."""
        lat, lon = self.frame.to_latlon(x, z)
        self._add(CMD_LOITER_TURNS, FRAME_TERRAIN, [round(turns, 2), 0, round(radius, 1), 1, round(lat, 7), round(lon, 7), agl],
                  ALT_TERRAIN, agl)

    def land_at(self, x: float, z: float) -> None:
        lat, lon = self.frame.to_latlon(x, z)
        self._add(CMD_LAND, FRAME_RELATIVE, [0, 0, 0, None, round(lat, 7), round(lon, 7), 0], ALT_RELATIVE, 0)

    def rtl(self) -> None:
        self._add(CMD_RTL, FRAME_MISSION, [0, 0, 0, 0, 0, 0, 0])

    def plan(self) -> dict:
        lat, lon = self.home
        return {
            "fileType": "Plan", "groundStation": "QGroundControl", "version": 1,
            "geoFence": {"circles": [], "polygons": [], "version": 2},
            "rallyPoints": {"points": [], "version": 2},
            "mission": {
                "version": 2, "firmwareType": AUTOPILOT_ARDUPILOT,
                "vehicleType": TYPE_FIXED_WING if self.fixed else TYPE_QUAD,
                "cruiseSpeed": round(self.cruise, 1), "hoverSpeed": round(self.cruise, 1),
                "globalPlanAltitudeMode": ALT_MIXED,
                "plannedHomePosition": [round(lat, 7), round(lon, 7), round(self.home_amsl, 1)],
                "items": self.items,
            },
        }


def _len(pts) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def _dedup(pts, eps: float = 1.0) -> list:
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > eps:
            out.append(p)
    return out


def build(cov) -> tuple[str, bytes, dict]:
    """(nom de l'archive, contenu .zip, résumé) pour le plan calculé."""
    sim, w, fl = cov.sim, cov.world, cov.fleet
    plan = cov.plan
    files: dict[str, str] = {}
    rows = [["mode", "drone", "role", "sortie", "fichier", "points", "km", "duree_estimee_min", "hauteur_sol_m"]]
    count = {"day": 0, "night": 0, "relais": 0}
    for mode, label in MODES.items():
        for cid, route in plan[mode].items():
            if not route.tasks:
                continue
            c = route.c
            d = fl.by_id[cid]
            sim_res = route.simulate(keep_path=True)
            cruise = d.m.v_cruise
            home_amsl = w.height_at(*c.home)
            k = 0
            for sortie in sim_res.get("sorties", []):
                pts = _dedup([p for p in sortie])
                # la sortie part du point de départ et y revient : décollage et RTL les remplacent
                while pts and math.hypot(pts[0][0] - c.home[0], pts[0][1] - c.home[1]) < 1.0:
                    pts = pts[1:]
                while pts and math.hypot(pts[-1][0] - c.home[0], pts[-1][1] - c.home[1]) < 1.0:
                    pts = pts[:-1]
                if not pts:
                    continue
                k += 1
                m = Mission(w.frame, c.home, home_amsl, c.fixed, cruise, vtol=d.m.vtol)
                m.takeoff(c.agl)
                m.speed()
                for p in pts:
                    if len(p) > 2 and p[2] > 0:                      # point de guet : orbite complète
                        m.loiter_turns(p[0], p[1], c.agl, p[2], c.orbit_turns)
                    else:
                        m.waypoint(p[0], p[1], c.agl)
                m.rtl()
                name = f"{label}/{cid}/{cid}-{label}-sortie-{k:02d}.plan"
                files[name] = json.dumps(m.plan(), ensure_ascii=False, indent=1)
                km = _len([c.home] + pts + [c.home]) / 1000
                rows.append([label, cid, c.role, k, name, len(pts), f"{km:.1f}", f"{km * 1000 / c.v / 60:.0f}", f"{c.agl:.0f}"])
                count[mode] += 1
    for q in plan.get("relays", []):
        d = fl.by_id.get(q["drone"])
        if d is None:
            continue
        home = getattr(d, "base_home", d.home)
        m = Mission(w.frame, home, w.height_at(*home), d.m.fixed_wing, d.m.v_cruise)
        m.takeoff(60.0)
        m.speed()
        m.waypoint(q["x"], q["z"], 60.0)
        m.land_at(q["x"], q["z"])
        name = f"relais/{q['drone']}-pose-point-haut.plan"
        files[name] = json.dumps(m.plan(), ensure_ascii=False, indent=1)
        km = math.hypot(q["x"] - home[0], q["z"] - home[1]) / 1000
        rows.append(["relais", q["drone"], "relais", 1, name, 2, f"{km:.1f}", f"{km * 1000 / max(d.m.v_cruise, 1) / 60:.0f}", "60"])
        count["relais"] += 1

    buf = io.StringIO()
    csv.writer(buf, delimiter=";").writerows(rows)
    files["resume.csv"] = "﻿" + buf.getvalue()                 # BOM : accents lisibles dans Excel
    files["LISEZMOI.txt"] = _readme(cov, count)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    stamp = f"{getattr(w, 'zone', 'zone')}-j{sim.weather.day + 1}-{sim.weather.clock().replace(':', 'h')}"
    summary = {"files": len(files), "day": count["day"], "night": count["night"], "relais": count["relais"]}
    return f"plan-surveillance-{stamp}.zip", out.getvalue(), summary


def _readme(cov, count: dict) -> str:
    w = cov.sim.weather
    msg = cov.message or {}
    p = msg.get("plan") or {}
    day, night = p.get("day") or {}, p.get("night") or {}
    h = lambda s: f"{s / 3600:.1f} h" if s else "-"
    return f"""PLAN DE SURVEILLANCE - export pour QGroundControl
==================================================

Contenu
  jour/<drone>/   une mission par sortie (une batterie) du plan de jour : guet fumée et balayage thermique ciblé
  nuit/<drone>/   une mission par sortie du plan de nuit : balayage thermique seul
  relais/         vol de chaque Relais jusqu'à son point haut, puis atterrissage sur place
  resume.csv      liste des missions : drone, sortie, nombre de points, km, durée estimée

Plan calculé par l'orchestrateur : {count['day']} sorties de jour (cycle {h(day.get('cycle_s'))}),
{count['night']} sorties de nuit (cycle {h(night.get('cycle_s'))}), {count['relais']} Relais.
Vent pris en compte au moment du calcul : le plus fort du vent moyen et du vent du moment ({max(w.wind_speed, getattr(w, 'base_speed', 0)):.0f} m/s).

Ouvrir une mission
  QGroundControl > Plan > Ouvrir (icône dossier) > choisir le fichier .plan > Charger vers le véhicule.
  Voler les sorties dans l'ordre : sortie 01, échange de batterie, sortie 02, etc. La dernière sortie
  terminée, le cycle recommence à la sortie 01.

Structure de chaque mission
  1 décollage à la hauteur de mission (hauteur relative au point de départ)
  2 vitesse de croisière du modèle (vitesse air pour ArduPlane, vitesse sol pour ArduCopter)
  3 points de passage en hauteur AU-DESSUS DU TERRAIN (cadre MAV_FRAME_GLOBAL_TERRAIN_ALT) ;
    aux points de guet fumée (Sentinelles, de jour), une orbite d'un tour (NAV_LOITER_TURNS) : la caméra
    regarde devant l'aile, le tour complet balaie tout l'horizon
  4 retour au point de départ (RTL)

À vérifier avant le vol
  - Suivi du terrain : ArduPilot doit avoir TERRAIN_ENABLE = 1 et les données de relief (carte SD, ou
    fournies par QGroundControl en vol). Sans elles, les points en cadre terrain sont refusés.
  - ArduPlane : le RTL finit en cercle au-dessus du point de départ ; régler RTL_AUTOLAND ou atterrir à la main.
  - Éclaireurs et Largueurs (avions à décollage vertical, QuadPlane) : Q_ENABLE = 1, décollage NAV_VTOL_TAKEOFF ;
    régler Q_RTL_MODE = 1 pour que le RTL finisse par un atterrissage vertical sur le point de départ.
  - Les sorties ont été découpées pour la batterie et le vent du calcul. Le retour automatique sur batterie
    faible (BATT_FS_*) reste la sécurité : ne pas le désactiver.
  - Le point de départ des missions est la base du drone dans la simulation : le vérifier sur le terrain.
  - Réglementation : hauteur maximale autorisée, vol hors vue, survol des habitations, autorisations locales.

Coordonnées WGS84. Fichiers au format QGroundControl (.plan, mission version 2), autopilote ArduPilot.
"""


def message(cov) -> dict:
    name, data, summary = build(cov)
    return {"type": "coverage_export", "name": name, "zip_b64": base64.b64encode(data).decode("ascii"),
            "size": len(data), **summary}
