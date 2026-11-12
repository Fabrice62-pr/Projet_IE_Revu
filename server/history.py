"""Historique des simulations (lot F) : bilans chiffrés, courbes, replay, comparaison, export.

Tout est recalculé à partir de la base (server/data/simulations.db) ; rien n'est ajouté pendant
la simulation, sauf les piétons (table people_snapshots, schéma v6) pour le replay.

Temps : secondes SIMULÉES depuis le début du monde (colonne sim_time).
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import statistics
import zipfile
from pathlib import Path

GROUND_STATES = {"IDLE", "CHARGING", "STARTING"}     # drone posé à la base
MAX_GAP_S = 5.0                                      # trou dans la télémétrie : on ne compte pas le vol
FIRE_SEEN = ("fire_detected", "fire_report", "vision_fire", "vision_smoke")
POACH_SEEN = ("poachers_detected", "poachers_report")

# courbes du bilan (champs de l'état du monde, un échantillon par seconde simulée)
SERIES = {
    "burning_cells": "Cellules en feu",
    "burnt_cells": "Cellules brûlées",
    "observing_drones": "Drones en observation",
    "available_action_drones": "Drones d'action disponibles",
    "available_fire_trucks": "Camions disponibles",
    "engaged_fire_trucks": "Camions engagés",
    "available_ambulances": "Ambulances disponibles",
    "casualties_waiting": "Victimes en attente",
    "casualties_in_care": "Victimes prises en charge",
    "casualties_admitted": "Victimes admises",
    "park_visitors": "Visiteurs dans les parcs",
    "wind_speed": "Vent (m/s)",
    "wind_gust": "Rafales (m/s)",
    "humidity": "Humidité (%)",
    "temperature": "Température (°C)",
    "fuel_moisture": "Humidité de la végétation (%)",
    "rain_mm_h": "Pluie (mm/h)",
}
# état du monde envoyé avec chaque image du replay (bandeau d'information)
WORLD_HUD = ("clock", "day", "is_night", "wind_speed", "wind_dir_deg", "wind_gust", "temperature", "humidity",
             "precipitation", "burning_cells", "burnt_cells", "fire_danger_name", "casualties_waiting",
             "available_ambulances", "available_fire_trucks", "available_action_drones", "park_visitors")

# indicateurs de la liste et de la comparaison : clé -> (libellé, unité, sens : +1 plus c'est grand mieux c'est)
SUMMARY_FIELDS = {
    "duration_s": ("Durée simulée", "s", 0),
    "fires": ("Feux (épisodes)", "", 0),
    "fire_foci": ("Foyers allumés", "", 0),
    "fire_detect_med_s": ("Délai de détection du feu (médiane)", "s", -1),
    "fire_engage_med_s": ("Délai d'arrivée des pompiers (médiane)", "s", -1),
    "fire_control_med_s": ("Durée des feux (médiane)", "s", -1),
    "burnt_ha": ("Surface brûlée", "ha", -1),
    "peak_burning": ("Cellules en feu au maximum", "", -1),
    "casualties": ("Victimes", "", 0),
    "admitted": ("Victimes admises à l'hôpital", "", 1),
    "died": ("Décès", "", -1),
    "alert_med_s": ("Délai d'alerte (médiane)", "s", -1),
    "on_scene_med_s": ("Délai d'arrivée de l'ambulance (médiane)", "s", -1),
    "admission_med_s": ("Délai d'admission (médiane)", "s", -1),
    "reported_by_drone_pct": ("Victimes signalées par un drone", "%", 1),
    "poacher_groups": ("Groupes de braconniers", "", 0),
    "poacher_detect_med_s": ("Délai de repérage des braconniers (médiane)", "s", -1),
    "poachers_arrested": ("Braconniers interpellés", "", 1),
    "poachers_escaped": ("Braconniers enfuis", "", -1),
    "drone_flight_h": ("Temps de vol cumulé des drones", "h", 0),
    "drone_km": ("Distance parcourue par les drones", "km", 0),
    "battery_returns": ("Retours pour batterie faible", "", -1),
    "detections": ("Détections de la vision", "", 0),
    "vision_precision_pct": ("Précision de la vision simulée", "%", 1),
    "messages": ("Messages radio", "", 0),
    "operator_commands": ("Ordres de l'opérateur", "", 0),
    "wind_mean": ("Vent moyen", "m/s", 0),
    "humidity_min": ("Humidité minimale", "%", 0),
}

_cache: dict[int, tuple[tuple, dict]] = {}


# ======================================================================= outils

def _med(values) -> float | None:
    v = [x for x in values if x is not None]
    return round(statistics.median(v), 1) if v else None


def _j(text):
    return json.loads(text) if text else None


def _r(x, n=1):
    return None if x is None else round(x, n)


def run_row(conn: sqlite3.Connection, run_id: int) -> dict | None:
    r = conn.execute("SELECT id, uid, started_at, ended_at, end_reason, seed, scenario, scenario_path, "
                     "godot_version, last_sim_time, config_json FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    cfg = _j(d.pop("config_json")) or {}
    d["events_source"] = (cfg.get("vision") or {}).get("events_source")
    d["decision"] = _decision_source(conn, run_id)
    return d


def _decision_source(conn, run_id) -> str:
    """Qui a donné les ordres : règles internes de Godot, politique Python / n8n (mode décideur), opérateur."""
    srcs = {r[0]: r[1] for r in conn.execute(
        "SELECT source, COUNT(*) FROM commands WHERE run_id=? GROUP BY source", (run_id,))}
    auto = [s for s in srcs if s != "operateur"]
    return " + ".join(["règles Godot"] if not auto else auto) + (" + opérateur" if srcs.get("operateur") else "")


def _cell_area(maps_dir: Path | None, seed) -> float:
    """Surface d'une cellule de forêt (m²), lue dans la carte exportée par Godot (5 m × 5 m par défaut)."""
    try:
        meta = json.loads((maps_dir / f"{int(seed)}.json").read_text(encoding="utf-8"))
        return float(meta["fire_grid"]["cell"]) ** 2
    except (OSError, TypeError, ValueError, KeyError):
        return 25.0


def _events(conn, run_id, names) -> list[tuple[float, str, dict]]:
    q = ",".join("?" * len(names))
    return [(r[0], r[1], _j(r[2]) or {}) for r in conn.execute(
        f"SELECT sim_time, name, data_json FROM events WHERE run_id=? AND name IN ({q}) ORDER BY sim_time, id",
        (run_id, *names))]


# ======================================================================= bilan

def stats(conn: sqlite3.Connection, run_id: int, maps_dir: Path | None = None) -> dict | None:
    """Bilan complet d'une simulation (mis en cache tant qu'elle n'a pas avancé)."""
    run = run_row(conn, run_id)
    if run is None:
        return None
    key = (run["last_sim_time"], run["ended_at"])
    hit = _cache.get(run_id)
    if hit and hit[0] == key:
        return hit[1]
    out = {"run": run}
    out["fire"] = _fire(conn, run_id, _cell_area(maps_dir, run["seed"]))
    out["rescue"] = _rescue(conn, run_id)
    out["poaching"] = _poaching(conn, run_id)
    out["drones"] = _drones(conn, run_id)
    out["vision"] = _vision(conn, run_id)
    out["comms"] = _comms(conn, run_id)
    out["weather"] = _weather(conn, run_id)
    out["summary"] = _summary(run, out)
    _cache[run_id] = (key, out)
    return out


def forget(run_id: int) -> None:
    _cache.pop(run_id, None)


def _fire(conn, run_id, cell_m2) -> dict:
    """Épisodes de feu : du premier foyer à l'extinction complète (fire_extinguished / fire_over).
    Délai de détection = premier signalement (drone, vision : feu ou fumée) après l'allumage."""
    evs = _events(conn, run_id, ("fire_ignited", "spot_fire", "ignition_failed", "fire_extinguished", "fire_over",
                                 "fire_trucks_departed", "fire_truck_arrived", *FIRE_SEEN))
    episodes, cur, failed = [], None, 0
    for t, name, d in evs:
        if name == "ignition_failed":
            failed += 1
        elif name in ("fire_extinguished", "fire_over") and cur is None:
            # fire_over et fire_extinguished arrivent ensemble : le second complète l'épisode qui vient de finir
            prev = episodes[-1] if episodes else None
            if prev and prev["t_end"] is not None and t - prev["t_end"] < 10 and d.get("burnt_cells") is not None:
                prev["burnt_cells"] = d["burnt_cells"]
        elif name == "fire_ignited":
            if cur is None:
                cur = {"t_start": t, "position": d.get("position"), "foci": 0, "spots": 0, "t_detected": None,
                       "detected_by": None, "detect_kind": None, "t_trucks": None, "t_on_scene": None,
                       "t_end": None, "burnt_cells": None}
                episodes.append(cur)
            cur["foci"] += 1
        elif cur is None:
            continue
        elif name == "spot_fire":
            cur["spots"] += 1
        elif name in FIRE_SEEN:
            if cur["t_detected"] is None:
                cur["t_detected"] = t
                cur["detected_by"] = d.get("drone_id")
                cur["detect_kind"] = {"fire_detected": "drone", "fire_report": "drone",
                                      "vision_fire": "vision (feu)", "vision_smoke": "vision (fumée)"}[name]
        elif name == "fire_trucks_departed":
            cur["t_trucks"] = cur["t_trucks"] or t
        elif name == "fire_truck_arrived":
            cur["t_on_scene"] = cur["t_on_scene"] or t
        elif name in ("fire_extinguished", "fire_over"):
            if d.get("burnt_cells") is not None:
                cur["burnt_cells"] = d["burnt_cells"]
            cur["t_end"] = t
            cur = None
    for e in episodes:
        t0 = e["t_start"]
        e["detect_s"] = _r(e["t_detected"] - t0) if e["t_detected"] is not None else None
        e["trucks_s"] = _r(e["t_on_scene"] - t0) if e["t_on_scene"] is not None else None
        e["duration_s"] = _r(e["t_end"] - t0) if e["t_end"] is not None else None
        e["burnt_ha"] = _r(e["burnt_cells"] * cell_m2 / 1e4, 2) if e["burnt_cells"] is not None else None
    # surface brûlée sur toute la simulation : progression du compteur de l'état du monde
    w = conn.execute(
        "SELECT MIN(json_extract(world_json,'$.burnt_cells')), MAX(json_extract(world_json,'$.burnt_cells')), "
        "MAX(json_extract(world_json,'$.burning_cells')) FROM world_snapshots WHERE run_id=?", (run_id,)).fetchone()
    first = conn.execute("SELECT json_extract(world_json,'$.burnt_cells') FROM world_snapshots WHERE run_id=? "
                         "ORDER BY sim_time LIMIT 1", (run_id,)).fetchone()
    burnt = (w[1] - (first[0] or 0)) if w and w[1] is not None else 0
    return {
        "episodes": episodes, "ignition_failed": failed,
        "burnt_cells": burnt, "burnt_ha": round(burnt * cell_m2 / 1e4, 2), "cell_m2": cell_m2,
        "peak_burning": (w[2] if w else None) or 0,
        "detect_med_s": _med(e["detect_s"] for e in episodes),
        "trucks_med_s": _med(e["trucks_s"] for e in episodes),
        "duration_med_s": _med(e["duration_s"] for e in episodes),
    }


def _reporter_kind(rep: str | None) -> str:
    if not rep:
        return "inconnu"
    if rep.startswith(("ACT-", "SURV-")):
        return "drone (caméra)" if "cam" in rep else "drone"
    if rep.startswith(("FPT-", "GF-", "POL-", "BUCH-", "AMB-")):
        return "équipe au sol"
    return "témoin"


def _rescue(conn, run_id) -> dict:
    rows = []
    for r in conn.execute("SELECT * FROM casualties WHERE run_id=? ORDER BY t_injured", (run_id,)):
        d = dict(r)
        d.pop("run_id", None)
        ti = d.get("t_injured")
        for k, col in (("alert_s", "t_reported"), ("dispatch_s", "t_dispatched"), ("on_scene_s", "t_on_scene"),
                       ("admission_s", "t_admitted")):
            d[k] = _r(d[col] - ti) if d.get(col) is not None and ti is not None else None
        d["reporter_kind"] = _reporter_kind(d.get("reporter"))
        rows.append(d)
    count = lambda key: {k: sum(1 for x in rows if x.get(key) == k) for k in sorted({x.get(key) or "?" for x in rows})}
    unavailable = conn.execute("SELECT COUNT(*) FROM events WHERE run_id=? AND name='ambulance_unavailable'",
                               (run_id,)).fetchone()[0]
    reported = [x for x in rows if x.get("t_reported") is not None]
    return {
        "victims": rows, "count": len(rows),
        "admitted": sum(1 for x in rows if x.get("outcome") == "admis"),
        "died": sum(1 for x in rows if x.get("outcome") == "décédé"),
        "in_progress": sum(1 for x in rows if x.get("outcome") == "en cours"),
        "by_kind": count("kind"), "by_cause": count("cause"), "by_severity": count("severity_max"),
        "by_reporter": count("reporter_kind"),
        "reported_by_drone_pct": round(100 * sum(1 for x in reported if x["reporter_kind"].startswith("drone"))
                                       / len(reported)) if reported else None,
        "alert_med_s": _med(x["alert_s"] for x in rows),
        "dispatch_med_s": _med(x["dispatch_s"] for x in rows),
        "on_scene_med_s": _med(x["on_scene_s"] for x in rows),
        "admission_med_s": _med(x["admission_s"] for x in rows),
        "ambulance_unavailable": unavailable,
    }


def _poaching(conn, run_id) -> dict:
    """Groupes de braconniers : arrivée (1re apparition de la camionnette), repérage, issue."""
    groups: dict[str, dict] = {}
    for uid, t0, t1 in conn.execute("SELECT unit_id, MIN(sim_time), MAX(sim_time) FROM telemetry "
                                    "WHERE run_id=? AND kind='poacher_van' GROUP BY unit_id", (run_id,)):
        groups[uid] = {"unit_id": uid, "t_arrival": t0, "t_last": t1, "t_detected": None, "detected_by": None,
                       "arrested": 0, "escaped": 0, "over": False}
    arrests = 0
    for t, name, d in _events(conn, run_id, (*POACH_SEEN, "poacher_arrested", "poaching_over")):
        if name == "poacher_arrested":
            arrests += 1
            continue
        g = groups.setdefault(d.get("unit_id") or f"groupe {d.get('group')}", {
            "unit_id": d.get("unit_id"), "t_arrival": t, "t_last": t, "t_detected": None, "detected_by": None,
            "arrested": 0, "escaped": 0, "over": False})
        if name in POACH_SEEN and g["t_detected"] is None:
            g["t_detected"], g["detected_by"] = t, d.get("drone_id")
        elif name == "poaching_over":
            g["arrested"], g["escaped"], g["over"] = int(d.get("arrested") or 0), int(d.get("escaped") or 0), True
            g["t_over"] = t
    lst = sorted(groups.values(), key=lambda g: g["t_arrival"])
    for g in lst:
        g["detect_s"] = _r(g["t_detected"] - g["t_arrival"]) if g["t_detected"] is not None else None
    return {
        "groups": lst, "count": len(lst),
        "detected": sum(1 for g in lst if g["t_detected"] is not None),
        "arrested": max(arrests, sum(g["arrested"] for g in lst)),
        "escaped": sum(g["escaped"] for g in lst),
        "detect_med_s": _med(g["detect_s"] for g in lst),
    }


def _drones(conn, run_id) -> dict:
    per: dict[str, dict] = {}
    last: dict[str, tuple] = {}
    for uid, role, st, t, x, y, z, bat in conn.execute(
            "SELECT unit_id, role, state, sim_time, x, y, z, battery FROM telemetry "
            "WHERE run_id=? AND kind='drone' ORDER BY unit_id, sim_time", (run_id,)):
        d = per.setdefault(uid, {"id": uid, "role": role, "flight_s": 0.0, "distance_m": 0.0, "observe_s": 0.0,
                                 "manual_s": 0.0, "battery_min": 100.0, "states": {}})
        if bat is not None:
            d["battery_min"] = min(d["battery_min"], bat)
        p = last.get(uid)
        if p is not None:
            dt = t - p[0]
            if 0 < dt <= MAX_GAP_S:
                d["states"][p[1]] = d["states"].get(p[1], 0.0) + dt
                if p[1] not in GROUND_STATES:
                    d["flight_s"] += dt
                    if None not in (x, z, p[2], p[4]):
                        d["distance_m"] += ((x - p[2]) ** 2 + ((y or 0) - (p[3] or 0)) ** 2 + (z - p[4]) ** 2) ** 0.5
                if p[1] in ("OBSERVE", "TRACK"):
                    d["observe_s"] += dt
        last[uid] = (t, st, x, y, z)
    ev = {}
    for _t, name, data in _events(conn, run_id, ("takeoff", "battery_low", "drone_weather_return", "drone_released")):
        e = ev.setdefault(data.get("drone_id"), {"takeoff": 0, "battery_low": 0, "drone_weather_return": 0,
                                                 "drone_released": 0})
        e[name] += 1
    lst = []
    for d in sorted(per.values(), key=lambda d: d["id"]):
        e = ev.get(d["id"], {})
        lst.append({**d, "flight_s": round(d["flight_s"]), "distance_m": round(d["distance_m"]),
                    "observe_s": round(d["observe_s"]), "battery_min": round(d["battery_min"]),
                    "states": {k: round(v) for k, v in sorted(d["states"].items(), key=lambda kv: -kv[1])},
                    "takeoffs": e.get("takeoff", 0), "battery_returns": e.get("battery_low", 0),
                    "weather_returns": e.get("drone_weather_return", 0)})
    return {
        "drones": lst,
        "flight_h": round(sum(d["flight_s"] for d in lst) / 3600, 2),
        "km": round(sum(d["distance_m"] for d in lst) / 1000, 1),
        "observe_min": round(sum(d["observe_s"] for d in lst) / 60, 1),
        "takeoffs": sum(d["takeoffs"] for d in lst),
        "battery_returns": sum(d["battery_returns"] for d in lst),
        "weather_returns": sum(d["weather_returns"] for d in lst),
    }


def _vision(conn, run_id) -> dict:
    """Détections ayant produit un événement vision_*. Simulée : on connaît l'objet réel (fausse alerte =
    object_id « fp ») ; YOLO : l'objet n'est pas identifié, la précision se mesure en direct (lot E2)."""
    rows = conn.execute(
        "SELECT cls, source, COUNT(*), SUM(object_id='fp'), AVG(confidence), SUM(thermal) FROM detections "
        "WHERE run_id=? GROUP BY cls, source ORDER BY cls, source", (run_id,)).fetchall()
    by = [{"cls": c, "source": s, "count": n, "false": int(fp or 0) if s == "simulee" else None,
           "precision_pct": round(100 * (1 - (fp or 0) / n)) if s == "simulee" and n else None,
           "conf_mean": _r(cm, 2), "thermal": int(th or 0)} for c, s, n, fp, cm, th in rows]
    sim = [b for b in by if b["source"] == "simulee"]
    n_sim = sum(b["count"] for b in sim)
    images = {k: n for k, n in conn.execute(
        "SELECT kind, COUNT(*) FROM images WHERE run_id=? GROUP BY kind", (run_id,))}
    drones = {d: n for d, n in conn.execute(
        "SELECT drone, COUNT(*) FROM detections WHERE run_id=? GROUP BY drone ORDER BY 2 DESC", (run_id,))}
    return {
        "by_class": by, "count": sum(b["count"] for b in by),
        "precision_pct": round(100 * (1 - sum(b["false"] for b in sim) / n_sim)) if n_sim else None,
        "by_drone": drones, "images": images,
    }


def _comms(conn, run_id) -> dict:
    services = {s or "?": n for s, n in conn.execute(
        "SELECT service, COUNT(*) FROM messages WHERE run_id=? GROUP BY service ORDER BY 2 DESC", (run_id,))}
    prio = {p or "?": n for p, n in conn.execute(
        "SELECT priority, COUNT(*) FROM messages WHERE run_id=? GROUP BY priority", (run_id,))}
    operator_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE run_id=? AND operator=1", (run_id,)).fetchone()[0]
    sources, actions = {}, {}
    for src, a in conn.execute("SELECT source, json_extract(action_json,'$.type') FROM commands WHERE run_id=?",
                               (run_id,)):
        sources[src] = sources.get(src, 0) + 1
        actions[a or "?"] = actions.get(a or "?", 0) + 1
    return {
        "messages": sum(services.values()), "by_service": services, "by_priority": prio,
        "operator_messages": operator_msgs, "commands_by_source": sources,
        "commands_by_type": dict(sorted(actions.items(), key=lambda kv: -kv[1])),
        "operator_commands": sources.get("operateur", 0),
    }


def _weather(conn, run_id) -> dict:
    r = conn.execute(
        "SELECT AVG(json_extract(world_json,'$.wind_speed')), MAX(json_extract(world_json,'$.wind_gust')), "
        "MIN(json_extract(world_json,'$.humidity')), MAX(json_extract(world_json,'$.temperature')), "
        "MAX(json_extract(world_json,'$.rain_mm_h')), SUM(json_extract(world_json,'$.raining')), COUNT(*) "
        "FROM world_snapshots WHERE run_id=?", (run_id,)).fetchone()
    return {"wind_mean": _r(r[0]), "gust_max": _r(r[1]), "humidity_min": _r(r[2]), "temperature_max": _r(r[3]),
            "rain_max_mm_h": _r(r[4]), "rain_pct": round(100 * (r[5] or 0) / r[6]) if r[6] else None}


def _summary(run, s) -> dict:
    f, r, p, d, v, c, w = s["fire"], s["rescue"], s["poaching"], s["drones"], s["vision"], s["comms"], s["weather"]
    return {
        "duration_s": round(run["last_sim_time"] or 0), "fires": len(f["episodes"]),
        "fire_foci": sum(e["foci"] for e in f["episodes"]),
        "fire_detect_med_s": f["detect_med_s"], "fire_engage_med_s": f["trucks_med_s"],
        "fire_control_med_s": f["duration_med_s"], "burnt_ha": f["burnt_ha"], "peak_burning": f["peak_burning"],
        "casualties": r["count"], "admitted": r["admitted"], "died": r["died"],
        "alert_med_s": r["alert_med_s"], "on_scene_med_s": r["on_scene_med_s"], "admission_med_s": r["admission_med_s"],
        "reported_by_drone_pct": r["reported_by_drone_pct"],
        "poacher_groups": p["count"], "poacher_detect_med_s": p["detect_med_s"],
        "poachers_arrested": p["arrested"], "poachers_escaped": p["escaped"],
        "drone_flight_h": d["flight_h"], "drone_km": d["km"], "battery_returns": d["battery_returns"],
        "detections": v["count"], "vision_precision_pct": v["precision_pct"],
        "messages": c["messages"], "operator_commands": c["operator_commands"],
        "wind_mean": w["wind_mean"], "humidity_min": w["humidity_min"],
    }


# ======================================================================= courbes

def series(conn: sqlite3.Connection, run_id: int, max_points: int = 1500) -> dict:
    """Courbes de l'état du monde (+ drones en vol), sous-échantillonnées à max_points."""
    n = conn.execute("SELECT COUNT(*) FROM world_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    step = max(1, -(-n // max_points))
    cols = ", ".join(f"json_extract(world_json,'$.{k}')" for k in SERIES)
    rows = conn.execute(
        f"SELECT sim_time, {cols} FROM (SELECT sim_time, world_json, ROW_NUMBER() OVER (ORDER BY sim_time) AS rn "
        f"FROM world_snapshots WHERE run_id=?) WHERE (rn - 1) % ? = 0 ORDER BY sim_time", (run_id, step)).fetchall()
    flying = {t: k for t, k in conn.execute(
        "SELECT sim_time, SUM(state NOT IN ('IDLE','CHARGING','STARTING')) FROM telemetry "
        "WHERE run_id=? AND kind='drone' GROUP BY sim_time", (run_id,))}
    out = {"t": [r[0] for r in rows], "labels": {**SERIES, "flying_drones": "Drones en vol"}}
    for i, k in enumerate(SERIES, start=1):
        out[k] = [r[i] for r in rows]
    out["flying_drones"] = [flying.get(r[0]) for r in rows]
    return out


# ======================================================================= replay

def replay_index(conn: sqlite3.Connection, run_id: int) -> dict:
    """Tout ce qui est léger et utile d'un bloc pour le replay : bornes, feu, événements, messages, journal,
    images. Les positions (lourdes) arrivent par tranches : replay_chunk."""
    run = run_row(conn, run_id)
    tmin, tmax = conn.execute("SELECT MIN(sim_time), MAX(sim_time) FROM telemetry WHERE run_id=?", (run_id,)).fetchone()
    fire = [list(r) for r in conn.execute(
        "SELECT sim_time, cell, state, known FROM fire_changes WHERE run_id=? ORDER BY sim_time", (run_id,))]
    events = [[t, n, _j(d)] for t, n, d in conn.execute(
        "SELECT sim_time, name, data_json FROM events WHERE run_id=? ORDER BY sim_time, id", (run_id,))]
    msgs = [{"t": r[0], "from": r[1], "to": r[2], "service": r[3], "priority": r[4], "text": r[5], "operator": r[6]}
            for r in conn.execute("SELECT sim_time, sender, recipient, service, priority, text, operator FROM messages "
                                  "WHERE run_id=? ORDER BY sim_time, id", (run_id,))]
    logs = [{"t": r[0], "level": r[1], "text": r[2]} for r in conn.execute(
        "SELECT sim_time, level, text FROM logs WHERE run_id=? ORDER BY sim_time, id", (run_id,))]
    images = [{"t": r[0], "drone": r[1], "url": r[2], "kind": r[3], "mode": r[4]} for r in conn.execute(
        "SELECT sim_time, drone, url, kind, mode FROM images WHERE run_id=? ORDER BY sim_time", (run_id,))]
    has_people = conn.execute("SELECT COUNT(*) FROM people_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    return {"run": run, "t_min": tmin or 0.0, "t_max": tmax or run["last_sim_time"] or 0.0, "fire": fire,
            "events": events, "messages": msgs, "logs": logs, "images": images, "people_samples": has_people}


def replay_chunk(conn: sqlite3.Connection, run_id: int, t0: float, t1: float) -> dict:
    """Positions des unités (1/s), état du monde résumé, piétons et victimes (~1/2 s) entre t0 et t1."""
    frames: list[dict] = []
    cur = None
    for r in conn.execute(
            "SELECT sim_time, unit_id, kind, role, state, x, y, z, heading, battery, water, extra_json FROM telemetry "
            "WHERE run_id=? AND sim_time BETWEEN ? AND ? ORDER BY sim_time, unit_id", (run_id, t0, t1)):
        if cur is None or cur["t"] != r[0]:
            cur = {"t": r[0], "units": []}
            frames.append(cur)
        u = {"id": r[1], "kind": r[2], "role": r[3], "state": r[4], "x": r[5], "y": r[6], "z": r[7],
             "heading": r[8], "battery": r[9], "water": r[10], **(_j(r[11]) or {})}
        u.setdefault("known", True)
        cur["units"].append(u)
    hud_cols = ", ".join(f"json_extract(world_json,'$.{k}')" for k in WORLD_HUD)
    worlds = {r[0]: dict(zip(WORLD_HUD, r[1:])) for r in conn.execute(
        f"SELECT sim_time, {hud_cols} FROM world_snapshots WHERE run_id=? AND sim_time BETWEEN ? AND ?",
        (run_id, t0, t1))}
    for f in frames:
        f["world"] = worlds.get(f["t"])
    people = [{"t": t, **(_j(d) or {})} for t, d in conn.execute(
        "SELECT sim_time, data_json FROM people_snapshots WHERE run_id=? AND sim_time BETWEEN ? AND ? "
        "ORDER BY sim_time", (run_id, t0, t1))]
    return {"t0": t0, "t1": t1, "frames": frames, "people": people}


# ======================================================================= comparaison et export

def compare(conn: sqlite3.Connection, ids: list[int], maps_dir: Path | None = None) -> dict:
    runs = []
    for i in ids:
        s = stats(conn, i, maps_dir)
        if s is not None:
            runs.append({"run": s["run"], "summary": s["summary"]})
    fields = {k: {"label": v[0], "unit": v[1], "better": v[2]} for k, v in SUMMARY_FIELDS.items()}
    return {"fields": fields, "runs": runs}


def compare_csv(cmp: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    runs = cmp["runs"]
    w.writerow(["Indicateur", "Unité"] + [f"Simulation {r['run']['id']}" for r in runs])
    for key, label in (("scenario", "Scénario"), ("seed", "Graine"), ("started_at", "Début"),
                       ("decision", "Décisions"), ("events_source", "Source des alertes vision")):
        w.writerow([label, ""] + [r["run"].get(key) if r["run"].get(key) is not None else "" for r in runs])
    for key, f in cmp["fields"].items():
        w.writerow([f["label"], f["unit"]] + [_fr(r["summary"].get(key)) for r in runs])
    return "﻿" + buf.getvalue()     # BOM : Excel lit l'UTF-8 et les accents


def _fr(v) -> str:
    """Nombre au format français (virgule décimale) pour Excel."""
    if v is None:
        return ""
    return str(v).replace(".", ",") if isinstance(v, float) else str(v)


EXPORT_TABLES = ("events", "logs", "messages", "commands", "telemetry", "world_snapshots", "fire_changes",
                 "casualties", "images", "detections", "people_snapshots")


def export_zip(conn: sqlite3.Connection, run_id: int, maps_dir: Path | None = None) -> bytes:
    """Archive ZIP : bilan (JSON), une table CSV par type de données, configuration et règles."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        s = stats(conn, run_id, maps_dir)
        z.writestr("bilan.json", json.dumps(s, ensure_ascii=False, indent=2))
        z.writestr("indicateurs.csv", compare_csv(compare(conn, [run_id], maps_dir)))
        r = conn.execute("SELECT config_json, rules_text FROM runs WHERE id=?", (run_id,)).fetchone()
        if r[0]:
            z.writestr("config.json", json.dumps(json.loads(r[0]), ensure_ascii=False, indent=2))
        if r[1]:
            z.writestr("rules.json", r[1])
        for table in EXPORT_TABLES:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                continue
            cur = conn.execute(f"SELECT * FROM {table} WHERE run_id=?", (run_id,))
            cols = [c[0] for c in cur.description if c[0] != "run_id"]
            out = io.StringIO()
            w = csv.writer(out, delimiter=";")
            w.writerow(cols)
            for row in cur:
                d = dict(row)
                w.writerow([d[c] for c in cols])
            z.writestr(f"{table}.csv", "﻿" + out.getvalue())
    return buf.getvalue()
