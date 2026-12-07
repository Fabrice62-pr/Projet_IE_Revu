"""Exécution du plan de couverture dans la simulation (planification de la surveillance, phase 3).

Avant la validation d'un plan (« planification.attendre_plan »), aucun drone ne décolle de lui-même en patrouille :
la carte s'ouvre, l'opérateur trace la zone, choisit ses drones et valide le plan.

Plan validé (ordre « coverage_launch ») :
  - les drones du plan suivent leur circuit (plan de jour, ou de nuit quand la caméra visible ne voit plus la fumée) ;
    chaque sortie part du point où le drone s'était arrêté et s'arrête quand la batterie impose le retour ;
    après l'échange de batterie, la sortie suivante reprend la suite ; en fin de circuit, le drone rentre directement
    à la base (comme dans le calcul du plan) et le cycle suivant repart du début à la sortie suivante ;
  - un drone du plan dérouté (feu, entraide, ordre de l'opérateur) reprend ses secteurs à son retour ;
  - les Relais du plan se posent sur leur point haut ;
  - les drones hors du plan restent au sol : ils partent sur ordre de l'opérateur, pour une intervention décidée par
    les règles, ou à la demande d'un autre drone (entraide, sim/v2v.py).

Passage unique (ordre « coverage_single », bouton du panneau) : la boucle s'arrête ; chaque drone finit le passage en
cours (ou en fait un, si le plan n'a pas commencé), rentre et reste au sol ; quand tous ont fini, le plan s'arrête de
lui-même (mission ponctuelle terminée). Désactivé : la surveillance reprend en boucle.

Mesures : avancement du cycle en cours, durée des cycles terminés (à comparer à la durée prévue), revisite mesurée
des secteurs balayés en thermique et des points de guet.
"""
from __future__ import annotations

import math

from .drones.drone import ground_speed
from .drones.physics import air_density, cold_factor
from .coverage_plan import EnergyModel, design_wind

TICK_S = 1.0


class DroneRun:
    """Avancement d'un drone sur son circuit, pour un mode (jour ou nuit)."""

    def __init__(self, route, mode: str):
        self.mode = mode
        self.craft = route.c
        self.pts: list[tuple[float, float]] = []
        self.tags: list[tuple[int, bool, str | None]] = []   # (tâche, fin de tâche, secteur ou « guet »)
        self.orbit: list[tuple[float, float]] = []          # (rayon, tours) de l'orbite sur le point ; 0 : passage
        last = {}                           # secteur coupé entre deux sorties : seul le dernier morceau le termine
        for k, task in enumerate(route.tasks):
            if task.get("sector"):
                last[task["sector"]] = k
        for k, task in enumerate(route.tasks):
            path = task["path"]
            sec = task.get("sector")
            for j, p in enumerate(path):
                self.pts.append((float(p[0]), float(p[1])))
                self.tags.append((k, j == len(path) - 1 and (sec is None or last[sec] == k), sec or "guet"))
                self.orbit.append((float(task.get("orbit") or 0.0), float(task.get("orbit_turns") or 1.0)))
        self.n = len(self.pts)
        self.done = 0                       # points atteints depuis le lancement (croissant)
        self.stop_at = self.n               # passage unique : le drone s'arrête quand done atteint stop_at
        self.cycle_t0: float | None = None
        self.cycles: list[float] = []       # durée des cycles terminés (s)
        self.skipped = 0                    # points sautés : hors de portée de la batterie avec le vent du moment
        self.sortie_from: int | None = None  # avancement au départ de la dernière sortie (sortie sans progrès : blocage)
        self.stall = 0
        self.length = [0.0]                 # longueur cumulée (avancement du cycle)
        for a, b in zip(self.pts, self.pts[1:]):
            self.length.append(self.length[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))

    @property
    def cursor(self) -> int:
        return self.done % self.n if self.n else 0

    def progress(self) -> float:
        if not self.n or self.length[-1] <= 0:
            return 0.0
        return self.length[self.cursor] / self.length[-1]


class PlanRunner:
    def __init__(self, cov, cfg: dict):
        self.cov, self.sim = cov, cov.sim
        self.fleet = cov.fleet
        self.waiting = bool(cfg.get("attendre_plan", True))   # rien ne décolle en patrouille avant un plan
        self.active = False
        self.plan: dict | None = None
        self.drones: set[str] = set()
        self.runs: dict[tuple[str, str], DroneRun] = {}       # (drone, mode) -> avancement
        self.relays: dict[str, dict] = {}
        self.started_t: float | None = None
        self.plan_t: float | None = None
        self.visits: dict[str, list[float]] = {}               # secteur / point de guet -> instants de passage
        self._acc = 0.0
        self._sorties = 0
        self.relief = float(cfg.get("marge_relief", 1.1))        # suivi du relief : montées
        self.margin = float(cfg.get("marge_batterie", 0.04))     # au-dessus du seuil de retour automatique du drone
        self.wind_k = float(cfg.get("marge_vent", 1.0))
        self.cfg = cfg
        self.single = False                                      # passage unique (mission ponctuelle) au lieu de la boucle

    # ------------------------------------------------------------- qui commande quel drone
    def governs(self, d) -> bool:
        return self.active and d.id in self.drones and d.m.role != "relais"

    def holds(self, d) -> bool:
        """Drone gardé au sol (pas de patrouille automatique) : plan attendu, ou drone hors du plan."""
        return (self.waiting and not self.active) or (self.active and d.id not in self.drones)

    @property
    def mode(self) -> str:
        return "night" if self.sim.weather.is_night else "day"

    def _run(self, d) -> DroneRun | None:
        # pas de circuit pour ce mode : le drone reste au sol (prendre le circuit de l'autre mode le ferait voler sur les
        # secteurs d'un autre drone, en suiveur)
        r = self.runs.get((d.id, self.mode))
        return r if r is not None and r.n else None

    # ------------------------------------------------------------- lancement, arrêt
    def start(self, plan: dict, t: float) -> str:
        fl = self.fleet
        self.plan = plan
        self.drones = set(plan["drones"])
        self.runs = {}
        for mode in ("day", "night"):
            for cid, route in plan[mode].items():
                if route.tasks and route.simulate()["km"] > 0:     # circuit tout hors de portée : pas de circuit
                    self.runs[(cid, mode)] = DroneRun(route, mode)
        self.relays = {q["drone"]: q for q in plan.get("relays", [])}
        self.visits = {}
        self.active, self.waiting = True, False
        self.started_t = t
        self.plan_t = (self.cov.message or {}).get("t")          # plan affiché au tableau de bord = plan en cours ?
        out = []
        for d in fl.drones:
            task = d.task or {}
            auto_patrol = task.get("type") == "patrol" and not task.get("plan")
            if d.id in self.drones:
                if auto_patrol or d.state in ("IDLE", "SWAP"):
                    fl.patrols.cancel(d, t)
                    d.manual = False
                if d.flying and auto_patrol:
                    nxt = self.task(d) if d.m.role != "relais" else None
                    d.assign(nxt or {"type": "return"}, t)
                out.append(d.id)
            elif d.flying and auto_patrol and not d.manual:     # hors du plan : la patrouille automatique s'arrête
                fl.patrols.cancel(d, t)
                d.assign({"type": "return"}, t)
        others = [d.id for d in fl.drones if d.id not in self.drones]
        self.sim.radio("PC", "drones", "drones", f"Plan de surveillance validé : {', '.join(out)} suivent leurs circuits. "
                       f"Les autres drones ({len(others)}) restent au sol, prêts à intervenir ou à aider.")
        self.sim.emit("coverage_plan_started", {"drones": out, "mode": self.mode})
        return f"Plan de surveillance lancé : {len(out)} drone(s), mode {'nuit' if self.mode == 'night' else 'jour'}"

    def stop(self, t: float, quiet: bool = False) -> str:
        if not self.active:
            return "Aucun plan en cours"
        self.active, self.waiting = False, True
        n = 0
        for d in self.fleet.drones:
            task = d.task or {}
            if d.id in self.drones and (task.get("plan") or task.get("type") == "relay" and task.get("plan_relay")):
                if d.flying or d.state == "RELAY_LANDED":
                    d.assign({"type": "return"}, t)
                    n += 1
        if not quiet:
            self.sim.radio("PC", "drones", "drones", "Plan de surveillance arrêté : retour à la base.")
        self.sim.emit("coverage_plan_stopped", {"drones": sorted(self.drones)})
        return f"Plan de surveillance arrêté : {n} drone(s) rentrent"

    def set_single(self, on: bool, t: float) -> str:
        """Passage unique (on) ou surveillance en boucle (off). Pendant un plan : chaque drone finit le passage en cours ;
        un drone qui vient de boucler son circuit ne repart pas."""
        self.single = bool(on)
        if self.single and self.active:
            for r in self.runs.values():
                r.stop_at = r.done if (r.done and r.done % r.n == 0) else (r.done // r.n + 1) * r.n
            for d in self.fleet.drones:                         # reparti pour un nouveau tour sans rien couvrir : rappelé
                r, task = self._run(d), d.task or {}
                if (r is not None and d.id in self.drones and d.flying and task.get("plan") == r.mode
                        and r.done == r.stop_at and task.get("start") == r.done):
                    d.assign({"type": "return"}, t)
        if not self.active:
            return ("Passage unique : au lancement, les drones feront leur circuit une fois puis resteront au sol" if self.single
                    else "Surveillance en boucle : au lancement, les drones referont leur circuit sans fin")
        if self.single:
            self.sim.radio("PC", "drones", "drones", "Passage unique : finissez votre passage en cours, puis restez au sol.")
            return "Passage unique : les drones du plan finissent leur passage puis restent au sol"
        self.sim.radio("PC", "drones", "drones", "Surveillance en boucle : reprenez vos circuits.")
        return "Surveillance en boucle : les drones du plan reprennent leurs circuits"

    def finished(self, d) -> bool:
        """Passage unique : le drone a fini son passage (circuit du mode en cours)."""
        r = self._run(d)
        return self.single and r is not None and r.done >= r.stop_at

    def _single_done(self, t: float) -> None:
        """Passage unique : tous les drones du plan ont fini leur passage et sont au sol -> fin de la mission."""
        ds = [d for d in self.fleet.drones if d.id in self.drones and d.m.role != "relais" and self._run(d) is not None]
        if not ds or not all(self.finished(d) and not d.flying for d in ds):
            return
        self.sim.radio("PC", "drones", "drones", "Passage unique terminé : toute la zone a été couverte une fois. Fin de mission.")
        self.sim.emit("coverage_single_done", {"drones": sorted(d.id for d in ds)})
        self.stop(t, quiet=True)
        self.sim.log(f"Passage unique terminé : {len(ds)} drone(s) au sol, plan de surveillance arrêté", "cmd")

    # ------------------------------------------------------------- sorties
    def task(self, d) -> dict | None:
        """Prochaine sortie ; un point qu'aucune sortie n'atteint (batterie pleine, vent du moment) est sauté."""
        r = self._run(d)
        if r is None:
            return None
        if self.single and r.done >= r.stop_at:                 # passage unique fini : le drone reste au sol
            return None
        if not d.flying:
            if r.sortie_from == r.done:                       # la sortie précédente n'a rien atteint
                r.stall += 1
            else:
                r.stall = 0
            if r.stall >= 2:                                    # deux échecs de suite sur le même point : sauté
                self._advance(d, r, self.sim.t, visit=False)
                r.stall = 0
        for _ in range(min(r.n, 60)):
            task = self._sortie(d, r)
            if task is not None or d.flying or d.energy < 0.95 * d.capacity:
                if task is not None and not d.flying:
                    r.sortie_from = r.done
                return task
            self._advance(d, r, self.sim.t, visit=False)      # batterie pleine et point inaccessible
        return None

    def _sortie(self, d, r: DroneRun) -> dict | None:
        """Prochaine sortie du drone, depuis sa position et avec l'énergie qui lui reste. None : rien de faisable.
        Même modèle d'énergie que le calcul du plan (coverage_plan.EnergyModel), avec le vent et la batterie du moment."""
        c, m, w = r.craft, d.m, self.sim.weather
        rho = air_density(self.sim.world.height_at(*d.home) + m.mission_agl, w.temperature)
        cap = m.energy_wh * cold_factor(w.temperature) if not d.flying else d.capacity
        em = EnergyModel(m, d.mass, rho, cap, design_wind(w, self.wind_k), self.cfg, c.turn_s)
        e = min(d.energy, cap)
        if not d.flying:
            e -= em.takeoff_e
        home = d.home
        pos = (d.x, d.z) if d.flying else home
        pts, p, orbits, radius, turns = [], pos, [], 0.0, 1.0
        for k in range(r.n - r.cursor):                         # fin du circuit : retour direct à la base
            i = r.cursor + k
            q = r.pts[i]
            _, _, de = em.leg(p, q)
            if r.tags[i][2] != "guet":                          # demi-tour, arrêt et relance en bout de passe
                de += em.turn_e
            elif r.orbit[i][0] > 0:                             # tour d'horizon en orbite sur le point de guet
                de += em.orbit(*r.orbit[i])[2]
            if e - de - em.rtl_need(q, home) < em.margin_e:
                break
            e -= de
            if r.tags[i][2] == "guet" and r.orbit[i][0] > 0:
                orbits.append(len(pts))
                radius, turns = r.orbit[i]
            pts.append(q)
            p = q
        if not pts:
            return None
        self._sorties += 1
        task = {"type": "patrol", "points": pts, "agl": m.mission_agl, "zone": f"PLAN-{'nuit' if r.mode == 'night' else 'jour'}",
                "plan": r.mode, "start": r.done, "sortie": self._sorties}
        if orbits:                                              # points de guet : une orbite complète (Drone._target)
            task.update(orbits=orbits, orbit_radius=radius, orbit_turns=turns)
        return task

    # ------------------------------------------------------------- évolution
    def step(self, dt: float, t: float) -> None:
        if not self.active:
            return
        self._acc += dt
        if self._acc < TICK_S:
            return
        self._acc = 0.0
        if self.single:
            self._single_done(t)
            if not self.active:
                return
        w = self.sim.weather
        for d in self.fleet.drones:
            if d.id not in self.drones:
                continue
            if d.m.role == "relais":
                self._relay(d, t)
                continue
            task = d.task or {}
            if task.get("plan"):
                self._progress(d, task, t)
            # au sol, prêt : sortie suivante (les Sentinelles la reçoivent aussi par la règle « drone_ready »)
            if (d.state == "IDLE" and not d.manual and not d.failsafe and task.get("type") in (None, "return")
                    and w.wind_speed <= d.m.wind_max and w.gust_now <= 1.5 * d.m.wind_max and getattr(d, "external", None) is None):
                nxt = self.task(d)
                if nxt is not None:
                    d.assign(nxt, t)

    def _progress(self, d, task: dict, t: float) -> None:
        r = self.runs.get((d.id, task["plan"]))
        if r is None:
            return
        reached = task["start"] + min(d.wp, len(task["points"]))
        if r.cycle_t0 is None:
            r.cycle_t0 = task.get("since", t)
        while r.done < reached:
            self._advance(d, r, t)
        if d.wp >= len(task["points"]) and d.state == "PATROL":   # sortie terminée : retour, échange de batterie
            d.assign({"type": "return"}, t)

    def _advance(self, d, r: DroneRun, t: float, visit: bool = True) -> None:
        """Point suivant du circuit : atteint (visit) ou sauté."""
        if r.cycle_t0 is None:
            r.cycle_t0 = t
        i = r.done % r.n
        _, end, what = r.tags[i]
        if not visit:
            r.skipped += 1
        elif end:                                               # secteur balayé ou point de guet atteint
            key = f"guet@{r.pts[i][0]:.0f},{r.pts[i][1]:.0f}" if what == "guet" else what   # point repassé : même clé
            self.visits.setdefault(f"{r.mode}:{key}", []).append(t)
        r.done += 1
        if r.done % r.n == 0 and r.skipped >= r.n:              # tout sauté (vent trop fort) : pas un cycle
            r.cycle_t0, r.skipped = t, 0
        elif r.done % r.n == 0:                                 # circuit bouclé : un cycle complet
            r.cycles.append(t - r.cycle_t0)
            r.cycle_t0 = t
            self.sim.emit("coverage_cycle", {"drone": d.id, "mode": r.mode, "cycle": len(r.cycles),
                                             "duration_s": round(r.cycles[-1]), "skipped": r.skipped})
            if d.connected:
                self.sim.radio(d.id, "PC", "drones", f"cycle {len(r.cycles)} du plan de {'nuit' if r.mode == 'night' else 'jour'} "
                                                   f"terminé en {r.cycles[-1] / 60:.0f} min"
                                                   + (f" ({r.skipped} point(s) hors de portée sautés)." if r.skipped else "."))
            r.skipped = 0

    def _relay(self, d, t: float) -> None:
        q = self.relays.get(d.id)
        if q is None or d.manual or d.failsafe:
            return
        task = d.task or {}
        if d.state == "IDLE" and task.get("type") in (None, "return") and d.battery_pct > 95:
            d.assign({"type": "relay", "target": (q["x"], q["z"]), "land": True, "agl": 60, "plan_relay": True}, t)

    # ------------------------------------------------------------- télémétrie
    def state(self) -> dict:
        out = {"active": self.active, "waiting": self.waiting and not self.active, "mode": self.mode, "single": self.single}
        if not self.active:
            return out
        drones = []
        for did in sorted(self.drones):
            d = self.fleet.by_id.get(did)
            if d is None:
                continue
            if d.m.role == "relais":
                drones.append({"id": did, "role": "relais", "state": d.state})
                continue
            r = self._run(d)
            task = d.task or {}
            e = {"id": did, "state": d.state, "on_plan": bool(task.get("plan")), "manual": d.manual}
            if r is not None:
                e.update(mode=r.mode, progress=round(100 * r.progress(), 1), cycles=len(r.cycles), finished=self.finished(d),
                         last_cycle_s=round(r.cycles[-1]) if r.cycles else None, skipped=r.skipped,
                         current_s=round(self.sim.t - r.cycle_t0) if r.cycle_t0 is not None else None)
            drones.append(e)
        rev = {}
        for mode in ("day", "night"):
            gaps = []
            for k, ts in self.visits.items():
                if k.startswith(mode + ":") and len(ts) >= 2:
                    gaps += [b - a for a, b in zip(ts, ts[1:])]
            if gaps:
                gaps.sort()
                rev[mode] = {"n": len(gaps), "median_s": round(gaps[len(gaps) // 2]), "max_s": round(gaps[-1])}
        out.update(drones=drones, started_t=self.started_t, plan_t=self.plan_t, revisit=rev,
                   visited={m: sum(1 for k in self.visits if k.startswith(m + ":")) for m in ("day", "night")})
        return out
