"""Validation des ordres envoyés par l'opérateur depuis le dashboard.

Seule une liste FERMÉE d'actions est acceptée ; chaque paramètre est vérifié et borné, et
l'action transmise à Godot est reconstruite à partir des seuls champs connus (jamais
l'objet reçu tel quel).

Trois familles :
  - drones     : un drone précis (passe sous contrôle manuel jusqu'à « release ») ;
  - services   : engagement des pompiers, gardes forestiers, police ;
  - simulation : panneau « Simulation » (feu, braconniers, météo, heure, pause, vitesse).
"""
from __future__ import annotations

import re

LIMIT = 15000.0   # carte Godot : 1200 m de côté ; carte réelle (sim/, Ifrane) : ~22 km, repère centré sur la ville

DRONE_ID = re.compile(r"^[A-Z]{2,5}-\d{1,2}$")
VICTIM_ID = re.compile(r"^(VICT-\d{1,4}|auto)$")
REQUEST_ID = re.compile(r"^D\d{1,5}$")
INCIDENT_ID = re.compile(r"^F\d{1,5}$")
ZONE_ID = re.compile(r"^Z\d{1,6}$")
UNIT_ID = re.compile(r"^([A-Z]{2,5}-\d{1,2}|all)$")

# action -> paramètres requis (en plus de "drone")
DRONE_ACTIONS = {
    "goto": ["target"], "orbit": ["target"], "observe": ["target"], "fight": ["target"],
    "refill": [], "return_base": [], "hold": [], "patrol": [], "track": ["group"], "release": [],
}
SERVICE_ACTIONS = {
    "dispatch_firefighters": ["target"], "dispatch_rangers": ["target"], "dispatch_police": ["target"],
    "evacuate_park": ["park"], "recall_firefighters": [], "recall_rangers": [], "recall_police": [],
    "dispatch_ambulance": ["target"], "recall_ambulances": [],
    "deploy_forward_base": ["target"], "recall_forward_base": [],     # base avancée mobile (simulation sim/)
}
SIM_ACTIONS = {
    "ignite": [], "spawn_poachers": [], "injure": ["position"], "rain": [], "stop_rain": [], "snow": [], "stop_snow": [],
    "set_wind": ["speed", "direction_deg"], "set_time": ["hour"], "sim_pause": ["paused"], "sim_speed": ["index"],
}
PRECIPITATIONS = {"bruine", "pluie", "averse", "orage"}


class CommandError(ValueError):
    pass


def _num(v, lo: float, hi: float, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise CommandError(f"« {name} » doit être un nombre")
    if not lo <= float(v) <= hi:
        raise CommandError(f"« {name} » hors limites ({lo} à {hi})")
    return float(v)


def _point(v, name: str) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise CommandError(f"« {name} » doit être un point [x, z]")
    return [round(_num(v[0], -LIMIT, LIMIT, name), 1), round(_num(v[1], -LIMIT, LIMIT, name), 1)]


def validate(raw) -> tuple[dict, str]:
    """Retourne (action propre, famille) ou lève CommandError."""
    if not isinstance(raw, dict):
        raise CommandError("ordre mal formé")
    kind = raw.get("type")
    if not isinstance(kind, str):
        raise CommandError("type d'ordre manquant")

    if kind == "set_camera":   # nacelle et mode de la caméra embarquée (n'enlève pas le drone aux règles)
        drone = raw.get("drone")
        if not isinstance(drone, str) or not DRONE_ID.match(drone):
            raise CommandError("identifiant de drone invalide")
        a = {"type": kind, "drone": drone}
        if "pitch" in raw:
            if raw["pitch"] not in ("avant", "oblique", "verticale"):
                raise CommandError("orientation de caméra inconnue")
            a["pitch"] = raw["pitch"]
        if "mode" in raw:
            if raw["mode"] not in ("auto", "visible", "thermique"):
                raise CommandError("mode de caméra inconnu")
            a["mode"] = raw["mode"]
        return a, "camera"

    if kind == "v2v_veto":     # annule une aide décidée entre drones (sim/v2v.py)
        req = raw.get("request")
        if not isinstance(req, str) or not REQUEST_ID.match(req):
            raise CommandError("identifiant de demande invalide")
        return {"type": kind, "request": req}, "drone"

    if kind == "ground_decision":   # moyens au sol : réponse du PC à l'avis de YOLO (sim/judge.py)
        inc = raw.get("incident")
        if not isinstance(inc, str) or not INCIDENT_ID.match(inc):
            raise CommandError("identifiant d'incident invalide")
        if not isinstance(raw.get("deploy"), bool):
            raise CommandError("décision attendue : oui ou non")
        return {"type": kind, "incident": inc, "deploy": raw["deploy"]}, "service"

    if kind == "grid_zone":    # zone dessinée sur la carte, quadrillée par un drone (sim/patrol.py)
        drone = raw.get("drone", "auto")
        if drone != "auto" and (not isinstance(drone, str) or not DRONE_ID.match(drone)):
            raise CommandError("identifiant de drone invalide")
        if raw.get("mission") not in ("patrouille", "intervention"):
            raise CommandError("mission inconnue (patrouille ou intervention)")
        pts = raw.get("polygon")
        if not isinstance(pts, (list, tuple)) or not 3 <= len(pts) <= 40:
            raise CommandError("la zone doit avoir de 3 à 40 sommets")
        poly = [_point(p, "polygon") for p in pts]
        area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2
        if not 400.0 <= area <= 1.0e8:
            raise CommandError("surface de la zone hors limites (0,04 ha à 100 km²)")
        a = {"type": kind, "drone": drone, "mission": raw["mission"], "polygon": poly}
        if raw.get("step") is not None:
            a["step"] = _num(raw["step"], 30, 1000, "step")
        return a, "drone"

    if kind == "coverage_analyse":   # planification : grande zone à surveiller, analysée par la simulation (sim/coverage.py)
        pts = raw.get("polygon")
        if not isinstance(pts, (list, tuple)) or not 3 <= len(pts) <= 60:
            raise CommandError("la zone doit avoir de 3 à 60 sommets")
        poly = [_point(p, "polygon") for p in pts]
        area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2
        if not 1.0e4 <= area <= 1.0e9:
            raise CommandError("surface de la zone hors limites (1 ha à 1 000 km²)")
        return {"type": kind, "polygon": poly}, "planification"

    if kind == "coverage_plan":      # drones choisis par l'opérateur pour la surveillance
        ids = raw.get("drones")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 40 or not all(isinstance(i, str) and DRONE_ID.match(i) for i in ids):
            raise CommandError("liste de drones invalide")
        a = {"type": kind, "drones": list(dict.fromkeys(ids))}
        if raw.get("part_thermique") is not None:
            a["part_thermique"] = _num(raw["part_thermique"], 0, 0.8, "part_thermique")
        return a, "planification"

    if kind in ("coverage_clear", "coverage_launch", "coverage_stop", "coverage_export"):   # effacer, lancer, arrêter, exporter
        return {"type": kind}, "planification"

    if kind == "coverage_single":    # passage unique (mission ponctuelle) ou surveillance en boucle
        return {"type": kind, "on": bool(raw.get("on", True))}, "planification"

    if kind == "zone_cancel":
        zone = raw.get("zone")
        if not isinstance(zone, str) or not ZONE_ID.match(zone):
            raise CommandError("identifiant de zone invalide")
        return {"type": kind, "zone": zone}, "drone"

    if kind in DRONE_ACTIONS:
        drone = raw.get("drone")
        if kind in ("release", "patrol") and drone == "all":   # rendre / faire décoller toute la flotte
            return {"type": kind, "drone": "all"}, "drone"
        if not isinstance(drone, str) or not DRONE_ID.match(drone):
            raise CommandError("identifiant de drone invalide")
        a = {"type": kind, "drone": drone}
        if "target" in DRONE_ACTIONS[kind]:
            a["target"] = _point(raw.get("target"), "target")
        if kind == "goto" and "altitude" in raw:
            a["altitude"] = _num(raw["altitude"], 10, 150, "altitude")
        if kind == "track":
            a["group"] = int(_num(raw.get("group"), 0, 10000, "group"))
        return a, "drone"

    if kind in SERVICE_ACTIONS:
        a = {"type": kind}
        if "target" in SERVICE_ACTIONS[kind]:
            a["target"] = _point(raw.get("target"), "target")
            a["count"] = int(_num(raw.get("count", 2), 1, 4, "count"))
        if kind == "evacuate_park":
            a["park"] = int(_num(raw.get("park"), 0, 9, "park"))
            a["count"] = int(_num(raw.get("count", 1), 1, 4, "count"))
        if kind == "dispatch_ambulance":
            a.pop("count", None)
            victim = raw.get("victim", "auto")
            if not isinstance(victim, str) or not VICTIM_ID.match(victim):
                raise CommandError("victime invalide")
            a["victim"] = victim
        if kind.startswith("recall_"):
            unit = raw.get("unit", "all")
            if not isinstance(unit, str) or not UNIT_ID.match(unit):
                raise CommandError("unité invalide")
            if kind in ("recall_firefighters", "recall_ambulances"):
                a["unit"] = unit
        return a, "service"

    if kind in SIM_ACTIONS:
        a = {"type": kind}
        if kind in ("ignite", "spawn_poachers"):
            pos = raw.get("position", "random")
            a["position"] = "random" if pos == "random" else _point(pos, "position")
        elif kind == "injure":
            a["position"] = _point(raw.get("position"), "position")
        elif kind in ("rain", "snow"):
            a["duration"] = _num(raw.get("duration", 60), 5, 3600, "duration")
            intensity = raw.get("intensity", "")
            if intensity:
                if intensity not in PRECIPITATIONS:
                    raise CommandError("intensité inconnue")
                a["intensity"] = intensity
        elif kind == "set_wind":
            a["speed"] = _num(raw.get("speed"), 0, 25, "speed")
            a["direction_deg"] = _num(raw.get("direction_deg"), 0, 360, "direction_deg")
        elif kind == "set_time":
            a["hour"] = _num(raw.get("hour"), 0, 24, "hour")
        elif kind == "sim_pause":
            if not isinstance(raw.get("paused"), bool):
                raise CommandError("« paused » doit être vrai ou faux")
            a["paused"] = raw["paused"]
        elif kind == "sim_speed":
            a["index"] = int(_num(raw.get("index"), 0, 7, "index"))   # Godot : 0..4 (x0,5 à x8) ; sim/ : jusqu'à x64
        return a, "simulation"

    raise CommandError(f"ordre non autorisé : {kind}")


SERVICES = {"pc", "drones", "pompiers", "gardes", "police", "urgences", "bucherons"}


def validate_radio(raw) -> dict:
    if not isinstance(raw, dict):
        raise CommandError("message mal formé")
    service = raw.get("service")
    text = raw.get("text")
    if service not in SERVICES:
        raise CommandError("destinataire inconnu")
    if not isinstance(text, str) or not text.strip():
        raise CommandError("message vide")
    return {"type": "radio", "service": service, "text": text.strip()[:500]}
