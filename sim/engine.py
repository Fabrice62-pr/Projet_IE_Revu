"""Cœur de la simulation : horloge à pas fixe, monde (relief, météo, feu), ordres de l'opérateur,
événements, journal et télémétrie au format du poste de commandement (voir server/main.py)."""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import numpy as np

from .fleet import Fleet
from .civil import Civil
from .coverage import Coverage
from .ground import Ground
from .judge import YoloJudge
from .orchestrator import Orchestrator
from .report import Bilan
from .world.fire import BURNING, Fire
from .world.hotspots import HotSources
from .world.weather import PRECIP, Weather
from .world.worldpack import ROOT, World

CIVIL_ACTIONS = ("dispatch_ambulance", "recall_ambulances", "evacuate_park", "spawn_poachers", "injure")
GROUND_ACTIONS = ("dispatch_firefighters", "recall_firefighters", "dispatch_rangers", "recall_rangers",
                  "dispatch_police", "recall_police", "deploy_forward_base", "recall_forward_base")
ENGINE_NAME = "sim-python 0.6 (phase 5 : services au sol et acteurs civils)"
DEFAULT_CONFIG = ROOT / "data" / "sim" / "config.json"


def load_config(path: Path | None = None) -> dict:
    return json.loads((path or DEFAULT_CONFIG).read_text(encoding="utf-8"))


class Simulation:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.seed = int(cfg.get("seed", 2026))
        self.rng = random.Random(self.seed)
        self.nrng = np.random.default_rng(self.seed)
        self.world = World(cfg.get("zone", "ifrane"))
        f = self.world.frame
        self.weather = Weather(cfg.get("weather", {}), cfg.get("clock", {}), f.lat0, f.lon0, self.rng)
        # flux aléatoire propre au feu : à graine égale, le feu ne dépend pas des tirages de la flotte
        # (comparaison de variantes à nombres aléatoires communs)
        self.fire = Fire(self.world, cfg.get("fire", {}), np.random.default_rng([self.seed, 1]))
        self.orch = None
        self.fleet = Fleet(self)
        self.hot = HotSources(self.world, cfg.get("sources_chaudes", {}), self.seed, self.fleet.base)   # feux de camp, barbecues
        self.coverage = Coverage(self, cfg.get("planification", {}))   # zone tracée, massifs, plan de couverture
        self.judge = YoloJudge(self)           # avis de YOLO, décision du PC pour les moyens au sol
        self.ground = Ground(self)
        self.civil = Civil(self)
        self.mavlink_exporter = None
        self.links = []

        self.dt = float(cfg.get("dt", 0.5))
        self.speeds = [float(s) for s in cfg.get("speeds", [0.5, 1, 2, 4, 8])]
        self.speed_index = int(cfg.get("speed_index", 1))
        self.paused = False
        self.t = 0.0
        self.uid = f"{int(time.time())}-{self.seed}-{random.randrange(10**6)}"
        self.outbox: list[dict] = []          # événements, journal, radio : vidés par le pont
        self.bilan = Bilan(self)              # indicateurs de la simulation (sim/report.py)
        self._last_danger = self.weather.danger()
        self._was_night = self.weather.is_night
        self._fire_was_active = False
        self.scenario = list(cfg.get("scenario_events", []))

        self.log(f"Monde « {self.world.meta['nom']} » chargé : {self.world.cols} x {self.world.rows} cellules "
                 f"de {self.world.cell:.0f} m, altitude {self.world.meta['altitude']['min']:.0f} à "
                 f"{self.world.meta['altitude']['max']:.0f} m")
        self.orch = Orchestrator(self)
        mcfg = self.cfg.get("mavlink", {})
        if mcfg.get("exportateur", {}).get("actif") or any(v.get("actif", True) for v in mcfg.get("vehicules", [])):
            from .mavlink_link import setup        # pymavlink n'est nécessaire que si MAVLink est configuré
            self.links = setup(self)
        self.emit("simulation_started", {"zone": self.world.zone, "seed": self.seed, "engine": ENGINE_NAME})

    # ------------------------------------------------------------- sorties
    @property
    def speed(self) -> float:
        return self.speeds[self.speed_index]

    def _ts(self) -> float:
        return round(self.t, 2)

    def log(self, text: str, level: str = "info") -> None:
        self.outbox.append({"type": "log", "t": self._ts(), "text": text, "level": level})
        print(f"[{self.weather.clock()}] {text}")

    def log_at(self, index: int, text: str, level: str = "info") -> None:
        """Ligne de journal insérée avant les messages déjà produits depuis `index` (ordre chronologique
        des règles : la règle, puis ses effets)."""
        self.outbox.insert(index, {"type": "log", "t": self._ts(), "text": text, "level": level})
        print(f"[{self.weather.clock()}] {text}")

    def emit(self, name: str, data: dict) -> None:
        self.outbox.append({"type": "event", "t": self._ts(), "name": name, "data": data, "world": self.world_state()})
        self.bilan.on_event(name, data, self.t)
        if self.orch is not None:                   # les règles réagissent à chaque événement
            self.orch.on_event(name, data)

    def radio(self, frm: str, to: str, service: str, text: str, priority: str = "normale") -> None:
        self.outbox.append({"type": "radio", "t": self._ts(), "from": frm, "to": to, "service": service,
                            "text": text, "priority": priority})
        if self.mavlink_exporter is not None:          # message d'un drone : aussi en STATUSTEXT (QGroundControl)
            self.mavlink_exporter.statustext(frm, text)

    def poll_links(self) -> None:
        """Liaisons MAVLink : télémétrie émise et ordres reçus (à appeler en temps réel)."""
        for link in self.links:
            link.poll()

    # ------------------------------------------------------------- évolution
    def step(self) -> None:
        dt = self.dt
        self.t += dt
        self._run_scenario()
        self.weather.step(dt)
        spots = self.fire.step(dt, self.weather, self.speed)
        self.hot.step(dt, self.t, self.weather.hour)
        self.fleet.step(dt, self.t)
        self.coverage.step(dt, self.t)
        self.judge.step(dt, self.t)
        self.ground.step(dt, self.t)
        self.ground.carried()
        self.civil.step(dt, self.t)
        if self.orch is not None:
            self.orch.step(dt)
        for r, c in spots:
            x, z = self.world.cell_center(r, c)
            self.emit("fire_spot", {"position": [round(x, 1), self.world.height_at(x, z), round(z, 1)]})
        self._watch()

    def _run_scenario(self) -> None:
        while self.scenario and float(self.scenario[0].get("t", 0)) <= self.t:
            ev = self.scenario.pop(0)
            if isinstance(ev.get("action"), dict):
                self.command(dict(ev["action"]), source="scénario")

    def _watch(self) -> None:
        d = self.weather.danger()
        if d != self._last_danger:
            self._last_danger = d
            self.emit("fire_danger_changed", {"level": d, "name": self.weather.state()["fire_danger_name"]})
        night = self.weather.is_night
        if night != self._was_night:
            self._was_night = night
            self.emit("nightfall" if night else "daybreak", {"clock": self.weather.clock()})
        active = self.fire.burning_count > 0
        if self._fire_was_active and not active:
            st = self.fire.stats()
            self.emit("fire_over", st)
            self.log(f"Plus aucun foyer actif : {st['burnt_area_ha']} ha parcourus par le feu", "ok")
        self._fire_was_active = active

    # ------------------------------------------------------------- ordres
    def command(self, a: dict, source: str = "opérateur") -> None:
        kind = str(a.get("type", ""))
        w = self.weather
        if kind in GROUND_ACTIONS:
            self.log(self.ground_command(a), "cmd")
            return
        if kind.startswith("coverage_"):
            self.log(self.coverage.command(a), "cmd")
            return
        if kind == "ground_decision":
            self.log(self.judge.decide(str(a.get("incident", "")), bool(a.get("deploy")), self.t), "cmd")
            return
        if kind in CIVIL_ACTIONS:
            text, _ = self.civil.command(a, self.t)
            self.log(text, "cmd")
            return
        if "drone" in a or kind in ("release", "set_camera", "v2v_veto", "grid_zone", "zone_cancel"):
            msg = self.fleet.command(a, self.t)
            if msg:
                if not a.get("_quiet"):                # consignes MAVLink en flux continu : sans journal
                    self.log(msg, "cmd")
                return
        if kind == "sim_pause":
            self.paused = bool(a.get("paused", not self.paused))
            self.log("Simulation en pause" if self.paused else "Reprise de la simulation")
        elif kind == "sim_speed":
            self.speed_index = max(0, min(len(self.speeds) - 1, int(a.get("index", 1))))
            self.log(f"Vitesse de simulation x{self.speed:g}")
        elif kind == "ignite":
            self._ignite(a.get("position", "random"), source)
        elif kind == "set_wind":
            w.set_wind(float(a["speed"]), float(a["direction_deg"]))
            self.emit("wind_changed", {"speed": w.wind_speed, "direction_deg": w.wind_dir})
            self.log(f"Vent : {w.wind_speed:.1f} m/s vers {w.wind_dir:.0f}°")
        elif kind in ("rain", "snow"):
            k = "neige" if kind == "snow" else str(a.get("intensity") or "pluie")
            if k != "neige" and k not in PRECIP:
                k = "pluie"
            w.start_precip(k, float(a.get("duration", 60)))
            self.log(f"Précipitations : {k} pendant {float(a.get('duration', 60)):.0f} s")
        elif kind in ("stop_rain", "stop_snow"):
            w.stop_precip()
            self.log("Fin des précipitations")
        elif kind == "set_time":
            w.set_time(float(a["hour"]))
            self.log(f"Heure réglée sur {w.clock()}")
        else:
            self.log(f"Ordre « {kind} » non disponible dans cette phase (services au sol : phase 5)", "warn")

    def ground_command(self, a: dict, incident=None) -> str:
        """Engagement / rappel des services au sol (opérateur ou règles). Retourne un texte de journal."""
        kind = a["type"]
        g = self.ground
        svc = {"firefighters": "pompiers", "rangers": "garde", "police": "police"}
        if kind.startswith("dispatch_"):
            service = svc[kind.split("_", 1)[1]]
            tgt = a.get("target")
            if not isinstance(tgt, (list, tuple)):
                return f"{kind} : cible absente"
            units = g.dispatch(service, (float(tgt[0]), float(tgt[-1])), int(a.get("count", 2)), self.t, incident,
                               a.get("unit") if a.get("unit") not in (None, "", "all") else None)
            for u in units:                        # poursuite d'un véhicule (braconniers) : itinéraire mis à jour
                if a.get("follow"):
                    u.task["follow"] = str(a["follow"])
            self._last_units = units
            return (f"{', '.join(u.id for u in units)} engagé(s)" if units else f"Aucun véhicule « {service} » disponible ou aucun itinéraire")
        if kind.startswith("recall_") and kind != "recall_forward_base":
            service = svc[kind.split("_", 1)[1]]
            units = g.recall(service, self.t, str(a.get("unit") or "all"), incident, a.get("follow"))
            self._last_units = units
            return f"{', '.join(u.id for u in units) or 'aucun véhicule'} rappelé(s)"
        if kind == "deploy_forward_base":
            tgt = a.get("target")
            v = g.deploy_forward_base((float(tgt[0]), float(tgt[-1])), self.t, incident) if isinstance(tgt, (list, tuple)) else None
            self._last_units = [v] if v else []
            return f"{v.id} en route ({', '.join(v.loaded)})" if v else "Base avancée indisponible (déjà déployée, aucun drone disponible ou aucun emplacement routier)"
        if kind == "recall_forward_base":
            units = g.recall_forward_base(self.t, incident)
            self._last_units = units
            return (f"{', '.join(u.id for u in units)} rappelée(s)" if units else "Aucune base avancée à rappeler")
        return f"Ordre « {kind} » inconnu"

    def _ignite(self, pos, source: str) -> None:
        if pos in ("random", "bosquet"):
            fc = self.cfg.get("fire", {})
            weights = self.world.risk if fc.get("allumage_selon_risque", True) else None   # sim/world/risk.py
            if pos == "bosquet":                        # campagnes : départ dans un bosquet de moins de 5 ha
                weights = (weights if weights is not None else 1.0) * self.fire.small_patches(
                    float(self.cfg.get("planification", {}).get("massif_min_ha", 5.0)))
            rc = self.fire.random_forest_cell(float(fc.get("random_ignition_max_km", 7)) * 1000, weights)
            if rc is None:
                self.log("Aucune cellule de forêt disponible pour un départ de feu", "warn")
                return
            rc = self.fire.ignite_cell(*rc)
        else:
            rc = self.fire.ignite_cell(*self.world.rc(float(pos[0]), float(pos[1])))
        if rc is None:
            self.log("Départ de feu impossible : rien à brûler à cet endroit", "warn")
            return
        x, z = self.world.cell_center(*rc)
        y = self.world.height_at(x, z)
        lat, lon = self.world.frame.to_latlon(x, z)
        fuel = self.world.meta["combustible"][str(int(self.world.fuel[rc]))]["nom"]
        self.fire.ignitions.append({"t": self._ts(), "x": x, "z": z, "source": source})
        self.emit("fire_started", {"position": [round(x, 1), round(y, 1), round(z, 1)], "lat": round(lat, 6),
                                   "lon": round(lon, 6), "fuel": fuel, "source": source})
        self.log(f"Départ de feu ({source}) : {lat:.5f}, {lon:.5f}, {y:.0f} m, {fuel}", "warn")

    # ------------------------------------------------------------- télémétrie
    def world_state(self) -> dict:
        s = self.weather.state()
        s.update(self.fire.stats())
        s.update({
            "zone": self.world.zone,
            **self.fleet.counts(), **self.ground.counts(), **self.civil.counts(),
        })
        return s

    def sim_block(self) -> dict:
        return {"paused": self.paused, "planning": self.coverage.busy, "speed": self.speed, "speed_index": self.speed_index,
                "speeds": self.speeds, "engine": ENGINE_NAME}

    def run_start(self) -> dict:
        return {
            "type": "run_start", "uid": self.uid, "t": self._ts(), "seed": self.seed,
            "scenario": self.cfg.get("scenario", ""), "scenario_path": "data/sim/config.json",
            "godot_version": ENGINE_NAME, "config": self.cfg, "rules_text": self.orch.text if self.orch else "",
        }

    def fire_near(self, x: float, z: float, radius: float) -> bool:
        """Vérité terrain : une cellule est-elle en feu à moins de radius ?"""
        k = int(radius / self.world.cell) + 1
        r, c = self.world.rc(x, z)
        return bool((self.fire.state[max(r - k, 0):r + k + 1, max(c - k, 0):c + k + 1] == BURNING).any())

    def burning_positions(self, limit: int = 2000) -> np.ndarray:
        return np.argwhere(self.fire.state == BURNING)[:limit]
