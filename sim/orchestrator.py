"""Moteur de règles d'automatisation : DÉCLENCHEUR -> CONDITIONS -> ACTIONS (portage Python du moteur
Godot, scripts/orchestration/orchestrator.gd, même format JSON).

Fichier : data/sim/rules.json — { "rules": [ ... ] }. Modifiable pendant la simulation : le fichier
est relu dès qu'il change, ou remplacé depuis la page « Règles » du poste de commandement.

Une règle :
{
  "name": "Alerte : un Éclaireur part confirmer",
  "on": "incident_update",                    # événement déclencheur (ou liste d'événements)
  "enabled": true,                            # facultatif
  "once_per": "event.incident",               # facultatif : au plus une fois par valeur
  "conditions": [ {"field": "event.observers", "op": "==", "value": 0} ],
  "actions": [
    {"type": "observe", "drone": "available:eclaireur", "count": 1, "reach": true,
     "target": "event.position", "on_none": "dispatch_failed"},
    {"type": "radio", "text": "{assigned} : décollez, confirmation de {incident}",
     "conditions": [ {"field": "event.assigned_count", "op": ">", "value": 0} ]}
  ]
}

Valeurs : "event.xxx" lit les données de l'événement, "world.xxx" l'état du monde ; dans les textes,
{xxx} et {world.xxx}. Opérateurs : == != > >= < <= contains in.
Chaque action peut avoir ses propres "conditions" (évaluées au moment de l'action) et un "delay"
(secondes de simulation). Les actions qui engagent des drones renseignent pour la suite de la règle
{assigned} (identifiants) et {assigned_count}.

Sélecteurs de drones ("drone") :
    "SEN-1"                     un drone
    "eclaireur", "role:eclaireur"           tous les drones d'un rôle
    "available:eclaireur"       au sol, prêts, non pilotés par l'opérateur
    "patrolling:sentinelle"     en patrouille
    "state:OBSERVE"             dans un état donné (option ":rôle")
    "incident:F1", "incident:F1:largueur"   engagés sur un incident
    "all"
Options : "count" (les N plus proches de "target"), "reach": true (seulement les drones capables
d'aller à la cible, d'y rester "loiter_s" et de revenir, vent compris), "on_none" (nom d'un
événement émis si aucun drone ne convient : permet une règle de repli).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from .world.worldpack import ROOT

DEFAULT_RULES = ROOT / "data" / "sim" / "rules.json"
LOITER = {"observe": 300.0, "drop": 90.0, "relay": 600.0, "patrol": 600.0}
GODOT_ONLY = {"dispatch", "refill_fire_truck", "report_casualty", "clear_track",
              "set_drone_param", "set_fire_param", "set_time_scale", "set_temperature"}


class Orchestrator:
    def __init__(self, sim, path: Path | None = None):
        self.sim = sim
        if path is None:
            path = ROOT / sim.cfg["rules_path"] if sim.cfg.get("rules_path") else DEFAULT_RULES
        self.path = Path(path)
        self.enabled = bool(sim.cfg.get("local_rules", True))
        self.rules: list[dict] = []
        self.text = ""
        self.fired = 0
        self.queue: list[tuple[float, int, dict, dict]] = []
        self._seq = 0
        self._depth = 0
        self._once: set[tuple[str, str]] = set()
        self._warned: set[str] = set()
        self._mtime = None
        self._check_acc = 0.0
        err = self.load()
        if err:
            sim.log(err, "warn")

    # ------------------------------------------------------------- chargement
    def load(self) -> str:
        if not self.path.exists():
            return f"Fichier de règles introuvable : {self.path}"
        self._mtime = self.path.stat().st_mtime
        err = self.set_rules_text(self.path.read_text(encoding="utf-8"))
        if not err:
            self.sim.log(f"{len(self.rules)} règles chargées ({self.path.relative_to(ROOT)})")
        return err

    def set_rules_text(self, text: str) -> str:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            return f"Erreur JSON ligne {e.lineno}, colonne {e.colno} : {e.msg}"
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            return 'Le texte doit être un objet { "rules": [ ... ] }'
        for r in data["rules"]:
            if not isinstance(r, dict) or "on" not in r:
                return 'Chaque règle doit être un objet contenant au moins le champ "on"'
        self.rules = data["rules"]
        self.text = text
        self._once.clear()
        return ""

    def save(self, text: str) -> str:
        """Nouvelles règles (page « Règles » du PC) : validées, appliquées, enregistrées dans le fichier."""
        err = self.set_rules_text(text)
        if err:
            return err
        self.path.write_text(text, encoding="utf-8")
        self._mtime = self.path.stat().st_mtime
        self.sim.log(f"Règles mises à jour depuis le poste de commandement ({len(self.rules)} règles)", "rule")
        self.sim.emit("rules_changed", {"count": len(self.rules), "source": "poste de commandement"})
        return ""

    def step(self, dt: float) -> None:
        t = self.sim.t
        while self.queue and self.queue[0][0] <= t:
            _, _, a, ctx = self.queue.pop(0)
            self.execute(a, ctx)
        self._check_acc += dt
        if self._check_acc >= 5.0:                  # le fichier a été modifié dans un éditeur ?
            self._check_acc = 0.0
            try:
                m = self.path.stat().st_mtime
            except OSError:
                return
            if m != self._mtime:
                err = self.load()
                if err:
                    self._mtime = m
                    self.sim.log(f"Règles non rechargées : {err}", "warn")
                else:
                    self.sim.emit("rules_changed", {"count": len(self.rules), "source": "fichier"})

    # ------------------------------------------------------------- évaluation
    def on_event(self, name: str, data: dict) -> None:
        if not self.enabled:
            return
        if self._depth > 8:
            self.sim.log("Chaîne d'événements trop profonde, arrêt (boucle de règles ?)", "warn")
            return
        self._depth += 1
        try:
            off = self.sim.cfg.get("orchestration", {}).get("regles_desactivees", [])   # campagnes : variantes de doctrine
            for rule in self.rules:
                if not rule.get("enabled", True) or rule.get("name") in off:
                    continue
                on = rule.get("on")
                if (on != name) if isinstance(on, str) else (name not in (on or [])):
                    continue
                ctx = dict(data, _event=name)
                if not self.check(rule.get("conditions", []), ctx):
                    continue
                key = rule.get("once_per")
                if key:
                    k = (str(rule.get("name", "")), str(self.resolve(key, ctx)))
                    if k in self._once:
                        continue
                    self._once.add(k)
                # la règle n'apparaît au journal que si une de ses actions a eu un effet (sinon une règle
                # sur un événement périodique, sans drone disponible, remplirait le journal)
                mark = len(self.sim.outbox)
                ctx["_acted"] = False
                for a in rule.get("actions", []):
                    if isinstance(a, dict):
                        self.execute(a, ctx)
                if ctx["_acted"]:
                    self.fired += 1
                    self.sim.log_at(mark, f"Règle « {rule.get('name', 'sans nom')} »", "rule")
        finally:
            self._depth -= 1

    def resolve(self, v, ctx: dict):
        if isinstance(v, str):
            if v.startswith("event."):
                return self._dig(ctx, v[6:])
            if v.startswith("world."):
                return self._dig(self.sim.world_state(), v[6:])
        return v

    @staticmethod
    def _dig(d, path: str):
        cur = d
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur

    def check(self, conds, ctx: dict) -> bool:
        if not isinstance(conds, list):
            return True
        for c in conds:
            if isinstance(c, dict) and not self.compare(self.resolve(c.get("field"), ctx), str(c.get("op", "==")),
                                                        self.resolve(c.get("value"), ctx)):
                return False
        return True

    @staticmethod
    def compare(a, op: str, b) -> bool:
        if op == "in":
            return isinstance(b, (list, tuple)) and a in b
        if a is None or b is None:
            return (op == "==" and a is None and b is None) or (op == "!=" and not (a is None and b is None))
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        if num(a) and num(b):
            x, y = float(a), float(b)
            return {"==": math.isclose(x, y), "!=": not math.isclose(x, y), ">": x > y, ">=": x >= y,
                    "<": x < y, "<=": x <= y}.get(op, False)
        if isinstance(a, bool) or isinstance(b, bool):
            return {"==": a == b, "!=": a != b}.get(op, False)
        sa, sb = str(a), str(b)
        return {"==": sa == sb, "!=": sa != sb, "contains": sb in sa}.get(op, False)

    def fmt(self, msg: str, ctx: dict) -> str:
        for k, v in ctx.items():
            if not k.startswith("_") or k in ("_event",):
                msg = msg.replace("{" + k + "}", str(v))
        if "{world." in msg:
            for k, v in self.sim.world_state().items():
                msg = msg.replace("{world." + k + "}", str(v))
        return msg

    # ------------------------------------------------------------- utilitaires
    def _xz(self, v, ctx):
        v = self.resolve(v, ctx)
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            return float(v[0]), float(v[-1])
        if isinstance(v, str) and v in self.sim.fleet.by_id:          # position d'un drone
            d = self.sim.fleet.by_id[v]
            return d.x, d.z
        return None

    def select(self, a: dict, ctx: dict, target=None, operator: bool = False, loiter_s: float = 0.0) -> list:
        fleet = self.sim.fleet
        s = self.fmt(str(self.resolve(a.get("drone", ""), ctx) or ""), ctx)   # ex. "incident:{incident}:largueur"
        parts = s.split(":")
        out = []
        for d in fleet.drones:
            role, st = d.m.role, d.state
            task = d.task or {}
            hit = (s in ("all", d.id, role) or s == f"role:{role}"
                   or (parts[0] == "available" and parts[-1] == role and d.available)
                   or (parts[0] == "patrolling" and parts[-1] == role and st == "PATROL")
                   or (parts[0] == "state" and len(parts) >= 2 and parts[1] == st and (len(parts) == 2 or parts[2] == role))
                   or (parts[0] == "incident" and len(parts) >= 2 and task.get("incident") == parts[1]
                       and st not in ("IDLE", "SWAP") and (len(parts) == 2 or parts[2] == role)))
            if not hit or (d.manual and not operator):
                continue
            out.append(d)
        if target is not None:
            if a.get("reach"):
                lo = float(self.resolve(a.get("loiter_s", loiter_s), ctx) or 0.0)
                out = [d for d in out if fleet.can_reach(d, target[0], target[1], lo)]
            out.sort(key=lambda d: math.hypot(d.x - target[0], d.z - target[1]))
        if "count" in a:
            out = out[:int(self.resolve(a["count"], ctx))]
        if operator:
            for d in out:
                d.manual = True
        return out

    def _assigned(self, ctx: dict, drones: list, a: dict, target=None) -> None:
        ctx["assigned"] = ", ".join(d.id for d in drones)
        ctx["assigned_count"] = len(drones)
        if drones:
            ctx["_acted"] = True
        if not drones and a.get("on_none"):
            data = {k: v for k, v in ctx.items() if not k.startswith("_")}
            data.update(action=a.get("type"), selector=str(self.resolve(a.get("drone", ""), ctx)))
            if target is not None:
                data["target"] = [round(target[0], 1), round(target[1], 1)]
            self.sim.emit(str(a["on_none"]), data)

    # ------------------------------------------------------------- actions
    def execute(self, a: dict, ctx: dict) -> None:
        delay = self.resolve(a.get("delay", 0), ctx)
        if isinstance(delay, (int, float)) and delay > 0:
            later = {k: v for k, v in a.items() if k != "delay"}
            self._seq += 1
            self.queue.append((self.sim.t + float(delay), self._seq, later, dict(ctx)))
            self.queue.sort(key=lambda q: (q[0], q[1]))
            ctx["_acted"] = True
            return
        if not self.check(a.get("conditions", []), ctx):
            return
        t = str(a.get("type", ""))
        if t not in ("patrol", "observe", "orbit", "drop", "fight", "relay", "return_base", "refill", "hold", "goto", "end_mission"):
            ctx["_acted"] = True
        sim, fleet, now = self.sim, self.sim.fleet, self.sim.t
        operator = bool(ctx.get("_operator"))
        inc = fleet.incident(self.resolve(a.get("incident", "event.incident"), ctx))

        if t == "patrol":
            center = self._xz(a["target"], ctx) if "target" in a else None
            ds = self.select(a, ctx, center, operator, LOITER["patrol"])
            out = []
            for d in ds:
                task = fleet.patrol_task(d, center, float(a.get("radius", 1000)))
                if task is not None:
                    d.assign(task, now)
                    out.append(d)
            self._assigned(ctx, out, a, center)
        elif t in ("observe", "orbit"):
            tgt = self._xz(a.get("target", "event.position"), ctx)
            if tgt is None:
                return self._warn("observe : cible absente")
            ds = self.select(a, ctx, tgt, operator, LOITER["observe"])
            for d in ds:
                task = fleet.observe_task(inc, d, tgt)
                if "radius" in a:
                    task["radius"] = float(self.resolve(a["radius"], ctx))
                d.assign(task, now)
            self._assigned(ctx, ds, a, tgt)
        elif t in ("drop", "fight"):
            tgt = self._xz(a.get("target", "event.position"), ctx)
            if tgt is None:
                return self._warn("drop : cible absente")
            ds = [d for d in self.select(a, ctx, tgt, operator, LOITER["drop"]) if d.m.payload and d.payload > 0]
            for d in ds:
                i = inc or fleet.operator_incident(d, tgt[0], tgt[1], now)
                # incident connu : visée tactique à bord (cellule la plus jeune) ; sinon le point de la règle
                d.assign(fleet.drop_task(i, d) if inc is not None else fleet.drop_task(i, d, tgt), now)
            self._assigned(ctx, ds, a, tgt)
        elif t == "relay":
            other = fleet.by_id.get(str(self.resolve(a.get("for", "event.unlinked_drone"), ctx)))
            if other is None:
                return self._warn("relay : drone à relayer inconnu")
            hover = float(self.resolve(a.get("altitude", 100), ctx))
            px, pz, landed = fleet.relay_point(fleet.relay_targets(other), hover)
            ds = self.select(a, ctx, (px, pz), operator, LOITER["relay"])
            for d in ds:
                d.assign({"type": "relay", "target": (px, pz), "agl": hover, "land": landed,
                          "incident": (other.task or {}).get("incident")}, now)
            ctx["relay_latlon"] = fleet._latlon(px, pz)
            ctx["relay_mode"] = "posé" if landed else f"en vol à {hover:.0f} m"
            self._assigned(ctx, ds, a, (px, pz))
        elif t in ("return_base", "refill"):
            ds = self.select(a, ctx, None, operator)
            for d in ds:
                d.assign({"type": "return"}, now)
            self._assigned(ctx, ds, a)
        elif t == "hold":
            ds = self.select(a, ctx, None, operator)
            for d in ds:
                d.assign({"type": "hold", "target": (d.x, d.z)}, now)
            self._assigned(ctx, ds, a)
        elif t == "goto":
            tgt = self._xz(a.get("target"), ctx)
            if tgt is None:
                return self._warn("goto : cible absente")
            ds = self.select(a, ctx, tgt, operator)
            for d in ds:
                d.assign({"type": "goto", "target": tgt, "agl": a.get("altitude")}, now)
            self._assigned(ctx, ds, a, tgt)
        elif t == "end_mission":
            if inc is None:
                return
            ds = [d for d in fleet.assigned(inc) if not d.manual]
            for d in ds:
                fleet.release_drone(d, now)
            self._assigned(ctx, ds, a)
        elif t == "release":
            sel = str(self.resolve(a.get("drone", ""), ctx))
            for d in fleet.drones:
                if sel in (d.id, "all") and d.manual:
                    d.manual = False
                    sim.log(f"{d.id} : retour sous le contrôle de l'orchestrateur", "cmd")
                    sim.emit("drone_released", {"drone": d.id, "role": d.m.role})
        elif t == "log":
            sim.log(self.fmt(str(a.get("message", "")), ctx), str(a.get("level", "info")))
        elif t == "radio":
            sim.radio(str(self.resolve(a.get("from", "PC"), ctx)), str(self.resolve(a.get("to", "drones"), ctx)),
                      str(a.get("service", "drones")), self.fmt(str(a.get("text", "")), ctx), str(a.get("priority", "normale")))
        elif t == "emit":
            payload = a.get("data", {})
            sim.emit(str(a.get("event", "custom")), {k: self.resolve(v, ctx) for k, v in payload.items()} if isinstance(payload, dict) else {})
        elif t == "set_param":
            sec, param = str(a.get("section", "orchestration")), str(a.get("param", ""))
            val = self.resolve(a.get("value"), ctx)
            target = {"orchestration": fleet.ocfg, "fire": None}.get(sec)
            if sec == "fire" and hasattr(sim.fire, param):
                setattr(sim.fire, param, val)
            elif target is not None:
                target[param] = val
            else:
                return self._warn(f"set_param : section inconnue « {sec} »")
            sim.log(f"Paramètre {sec}.{param} = {val}", "rule")
        elif t in ("dispatch_firefighters", "recall_firefighters", "dispatch_rangers", "recall_rangers",
                   "dispatch_police", "recall_police", "deploy_forward_base", "recall_forward_base"):
            b = {k: self.resolve(v, ctx) for k, v in a.items()}
            if "target" in b:
                b["target"] = list(self._xz(a["target"], ctx) or ()) or None
            iid = inc["id"] if inc else None
            text = sim.ground_command(b, iid)
            units = getattr(sim, "_last_units", [])
            ctx["assigned"] = ", ".join(u.id for u in units)
            ctx["assigned_count"] = len(units)
            if units:
                ctx["_acted"] = True
                sim.log(text, "cmd")
            elif a.get("on_none"):
                self._assigned(ctx, [], a)
        elif t in ("dispatch_ambulance", "recall_ambulances", "evacuate_park", "spawn_poachers", "injure"):
            b = {k: self.resolve(v, ctx) for k, v in a.items()}
            text, units = sim.civil.command(b, now)
            ctx["assigned"] = ", ".join(u.id for u in units)
            ctx["assigned_count"] = len(units)
            if units or t in ("recall_ambulances", "evacuate_park"):
                ctx["_acted"] = True
                sim.log(text, "cmd")
        elif t == "track":                            # filature d'un véhicule (braconniers) par un drone
            uid = str(self.resolve(a.get("unit", "event.unit_id"), ctx))
            pos = sim.civil.unit_position(uid)
            if pos is None:
                return
            ds = self.select(a, ctx, pos, operator, LOITER["observe"])
            for d in ds:
                d.assign(dict(fleet.observe_task(None, d, pos), follow=uid, radius=150.0, agl=100.0), now)
            self._assigned(ctx, ds, a, pos)
        elif t in ("ignite", "set_wind", "rain", "stop_rain", "snow", "stop_snow", "set_time"):
            b = {k: self.resolve(v, ctx) for k, v in a.items()}
            if t == "ignite" and isinstance(b.get("position"), (list, tuple)):
                b["position"] = list(self._xz(b["position"], ctx))
            sim.command(b, source="règle")
        elif t in GODOT_ONLY:
            if t not in self._warned:
                self._warned.add(t)
                sim.log(f"Action « {t} » pas encore disponible dans la simulation réelle (services au sol : phase 5)", "warn")
        else:
            self._warn(f"Action inconnue : « {t} »")

    def _warn(self, text: str) -> None:
        self.sim.log(text, "warn")
