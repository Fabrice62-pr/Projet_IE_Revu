"""Calcul du plan de couverture (planification de la surveillance, phase 2).

Entrées : massifs de la zone tracée (sim/coverage.py), drones choisis par l'opérateur.
Sorties : plan de jour et plan de nuit, durée de cycle, couverture, revisite, liaison radio, relais.

Deux niveaux de surveillance :
  - guet fumée (jour, Sentinelles) : points de guet espacés de « guet_maille_m » sur la forêt ; la couverture est
    vérifiée sur le relief (ligne de vue vers un panache naissant de « fumee_hauteur_m » à moins de
    « guet_portee_m ») ; des points sont ajoutés là où le relief cache la forêt. La caméra fumée ne voit que devant
    l'aile (champ de 102° pour la Sentinelle, ~280° avec ses deux caméras latérales fixes, « flotte.cameras_laterales ») :
    à chaque point de guet, l'aile fait un tour complet en orbite (« guet_orbite_tours », rayon d'orbite de sa fiche)
    pour que le tour d'horizon soit réel ;
  - balayage thermique : secteurs carrés de « secteur_m » parcourus en lignes parallèles espacées de la bande vue
    par la caméra thermique du drone (champ, inclinaison et hauteur de vol de sa fiche). La nuit, la caméra
    visible ne voit pas la fumée : le plan de nuit balaie toute la forêt en thermique.

Objectif : couvrir toute la forêt à chaque cycle, en un cycle le plus court possible (le drone le plus chargé fixe
la durée). Le jour, une part du temps de vol des Sentinelles (« part_thermique ») va au thermique, sur les secteurs
les plus à risque ; les multirotors (Éclaireurs, Largueurs) balaient en thermique les secteurs à risque à leur portée.

Passages selon le risque (jour) : chaque point de guet porte la part du risque de départ de feu qu'il surveille
(sim/world/risk.py). Une fois le plan équilibré, des points changent de Sentinelle et les plus exposés sont repassés
en cours de cycle, tant que l'attente moyenne avant un passage, pondérée par le risque, diminue et que le cycle le
plus long ne s'allonge pas de plus de « guet_repassage_part » (Planner.risk_passes).

Répartition : plus proche voisin en parallèle (le drone le moins chargé prend le secteur qui lui coûte le moins de
temps), puis amélioration 2-opt de chaque circuit. Circuits démêlés ensuite (Planner.untangle) : des secteurs changent
de drone pour qu'aucun drone ne survole les secteurs d'un autre (départ, trajets entre secteurs, retours), le cycle le
plus long n'augmentant pas de plus de 5 % ; l'entrée et la sortie de chaque balayage sont choisies selon le secteur
suivant ou la base (Planner.fit_sweeps). Avion : si deux lignes voisines sont plus proches que le diamètre de virage,
des lignes sont sautées (lane_order), chaque demi-tour reste un virage simple. Temps de vol : vitesse de croisière sans vent, virages en bout de
ligne, sorties limitées par la batterie (10 % de réserve, 15 % de marge, comme sim/fleet.py), retour à la base et
échange de batterie entre deux sorties ; un secteur trop long pour une sortie est repris à la suivante.
"""
from __future__ import annotations

import itertools
import math
import time

import cv2
import numpy as np

from .drones.drone import ground_speed
from .drones.physics import G, air_density, cold_factor
from .patrol import grid_cells
from .world.terrain import EARTH_R, K_RADIO

# teintes des drones : palette catégorielle de référence (mode sombre), ordre fixe, validée (contraste, daltonisme) ;
# au-delà de 8 drones, la carte trace les circuits en pointillé plutôt que de répéter une teinte seule
COLORS = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]


# ======================================================================= géométrie
def seg_len(pts) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def cut(pts, length: float):
    """Coupe une polyligne après `length` m : (début, reste)."""
    acc = 0.0
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        if acc + d >= length:
            f = (length - acc) / d if d > 0 else 0.0
            p = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
            return pts[:i] + [p], [p] + pts[i:]
        acc += d
    return list(pts), [pts[-1]]


def lane_order(lanes: list[int], k: int) -> list[int]:
    """Ordre de passage des lignes de balayage quand deux lignes voisines sont plus proches que le diamètre de virage
    de l'avion (k : écart minimal en lignes entre deux lignes successives, 1 : ordre simple). Comme les logiciels de
    relevé pour voilure fixe : on saute des lignes pour que chaque demi-tour soit un virage simple, et non une boucle.
    Jusqu'à 7 lignes : meilleur ordre (plus grand écart minimal, plafonné à k, puis trajet le plus court) ; au-delà :
    la ligne libre la plus proche à au moins k lignes, sinon la plus éloignée, depuis chaque ligne de départ."""
    lanes = sorted(lanes)
    if k <= 1 or len(lanes) <= 2:
        return lanes
    if len(lanes) <= 7:
        best = None
        for p in itertools.permutations(lanes):
            if p[0] > p[-1]:                                    # sens inverse : même trajet, traité par les variantes
                continue
            j = [abs(a - b) for a, b in zip(p, p[1:])]
            key = (min(min(j), k), -sum(j), [-x for x in p])
            if best is None or key > best[0]:
                best = (key, p)
        return list(best[1])
    cands = []
    for s0 in lanes:                                            # glouton depuis chaque ligne
        out, left = [s0], set(lanes) - {s0}
        while left:
            cur = out[-1]
            ok = [x for x in left if abs(x - cur) >= k]
            nxt = min(ok, key=lambda x: (abs(x - cur), x)) if ok else max(left, key=lambda x: (abs(x - cur), -x))
            out.append(nxt)
            left.discard(nxt)
        cands.append(out)
    i0 = lanes[0]                                               # pas fixe : 0, k, 2k… puis 1, k+1… (toujours dans le même sens)
    cands.append(sorted(lanes, key=lambda x: ((x - i0) % k, x)))
    m = k + 1                                                   # blocs de 2m lignes : 0, m, 1, m+1… puis m, 0, m+1, 1…
    blk = []
    for b in range(0, lanes[-1] - i0 + 1, 2 * m):
        pairs = [(i0 + b + q, i0 + b + m + q) for q in range(m)]
        blk += [x for a, c in pairs for x in ((a, c) if (b // (2 * m)) % 2 == 0 else (c, a))]
    have = set(lanes)
    cands.append([x for x in blk if x in have])
    best = None
    for out in cands:
        j = [abs(a - b) for a, b in zip(out, out[1:])]
        key = (min(min(j), k), -sum(j))
        if best is None or key > best[0]:
            best = (key, out)
    return best[1]


def sweep_variants(cells, k: int = 1) -> list[list[tuple[float, float]]]:
    """Les quatre trajectoires aller-retour possibles sur des mailles (x, z, ligne, colonne) (cf. patrol.sweep) ;
    k : écart minimal en lignes entre deux lignes successives (avion, voir lane_order)."""
    rows: dict[int, list] = {}
    for c in cells:
        rows.setdefault(c[2], []).append(c)
    order = lane_order(list(rows), k)
    out = []
    for desc in (False, True):
        for flip in (False, True):
            pts, rev = [], flip
            for r in (order[::-1] if desc else order):
                row = sorted(rows[r], key=lambda c: c[3], reverse=rev)
                run = [row[0]]
                for c in row[1:] + [None]:
                    if c is not None and abs(c[3] - run[-1][3]) == 1:
                        run.append(c)
                        continue
                    pts.append(run[0][:2])
                    if len(run) > 1:
                        pts.append(run[-1][:2])
                    run = [c]
                rev = not rev
            out.append(pts)
    return out


# ======================================================================= visibilité et liaison radio
def visible_from(world, x: float, z: float, h0: float, tx: np.ndarray, tz: np.ndarray, th: np.ndarray, k: int = 48) -> np.ndarray:
    """Ligne de vue d'un point (x, z, altitude h0) vers des cibles (tx, tz, altitude th) : relief et rotondité."""
    if not len(tx):
        return np.zeros(0, bool)
    t = np.linspace(0.0, 1.0, k + 2)[1:-1][None, :]
    xs = x + (tx[:, None] - x) * t
    zs = z + (tz[:, None] - z) * t
    c = np.clip(((xs - world.x0) / world.cell).astype(np.int32), 0, world.cols - 1)
    r = np.clip(((zs - world.z0) / world.cell).astype(np.int32), 0, world.rows - 1)
    d = np.hypot(tx - x, tz - z)[:, None]
    s = t * d
    bulge = s * (d - s) / (2 * K_RADIO * EARTH_R)
    ray = h0 + (th[:, None] - h0) * t
    return np.all(ray - bulge > world.dem[r, c], axis=1)


class Link:
    """Bilan de liaison LoRa (mêmes paramètres que sim/comms.py), vectorisé."""

    def __init__(self, world, radio):
        self.world, self.r = world, radio
        self.ok = radio.sens + radio.margin

    def reach(self, src, gs: float, tx, tz, th, gt: float) -> np.ndarray:
        x, z, h = src
        d_km = np.maximum(np.hypot(tx - x, tz - z) / 1000.0, 0.001)
        fspl = 32.44 + 20 * math.log10(self.r.f_mhz) + 20 * np.log10(d_km)
        base = self.r.p_tx + gs + gt - fspl - self.r.extra
        out = base >= self.ok                                  # en vue directe
        need = out & (base - self.r.obstacle < self.ok)        # seuls les liens que le relief peut couper
        if need.any():
            idx = np.flatnonzero(need)
            los = visible_from(self.world, x, z, h, tx[idx], tz[idx], th[idx], k=64)
            out[idx[~los]] = False
        return out


# ======================================================================= drones
def design_wind(weather, k: float = 1.0) -> tuple[float, float]:
    """Vent de calcul : le plus fort du vent du moment et du vent moyen (il fluctue de -60 % à +80 % autour du vent
    moyen), majoré de k. Le retour automatique embarqué reste la sécurité si le vent forcit pendant une sortie."""
    s = max(weather.wind_speed, getattr(weather, "base_speed", weather.wind_speed)) * k
    a = math.radians(weather.wind_dir)
    return math.cos(a) * s, math.sin(a) * s


class EnergyModel:
    """Modèle d'énergie commun au calcul du plan (Route.simulate) et à son exécution (coverage_exec.PlanRunner) : les
    sorties prévues sont celles que les drones voleront.
      - jambe p -> q : vitesse sol et puissance selon la direction, vent compris (Drone : ground_speed), × relief ;
      - un point n'est pris que si, une fois atteint, le drone reste au-dessus de son seuil de retour automatique
        (Drone.rtl_need_wh : retour + 90 s, × 1,2, + 10 % de réserve) avec une marge ;
      - décollage (montée), atterrissage, demi-tour en bout de passe."""

    N = 36

    def __init__(self, m, mass: float, rho: float, cap: float, wind: tuple[float, float], cfg: dict, turn_s: float):
        wx, wz = wind
        self.gs, self.pw = [], []
        for k in range(self.N):
            a = 2 * math.pi * k / self.N
            gs, va = ground_speed(m, rho, wx, wz, math.cos(a), math.sin(a))
            self.gs.append(gs)
            self.pw.append(m.power(mass, va, rho))
        self.relief = float(cfg.get("marge_relief", 1.1))
        self.cap = cap
        self.margin_e = float(cfg.get("marge_batterie", 0.04)) * cap
        self.reserve = 0.10 * cap
        self.p_cruise = m.power(mass, m.cruise_airspeed(rho), rho)
        self.turn_s = turn_s
        self.turn_e = self.p_cruise * turn_s / 3600.0
        climb_s = m.mission_agl / max(m.climb, 0.5) + 10.0
        self.takeoff_e = m.power(mass, 0.0, rho, m.climb, hover=m.vtol) * climb_s / 3600.0
        self.land_e = m.land_hover_wh(mass, rho)                 # VTOL : transition et descente verticale
        self.takeoff_s = climb_s + (8.0 if m.fixed_wing else 5.0)
        self.land_s = float(cfg.get("atterrissage_s", 40))

    def _k(self, dx: float, dz: float) -> int:
        return int(round(math.atan2(dz, dx) / (2 * math.pi) * self.N)) % self.N

    def leg(self, p, q) -> tuple[float, float, float]:
        """(longueur m, durée s, énergie Wh) de p à q."""
        dx, dz = q[0] - p[0], q[1] - p[1]
        L = math.hypot(dx, dz)
        if L < 1.0:
            return 0.0, 0.0, 0.0
        k = self._k(dx, dz)
        t = L / self.gs[k]
        return L, t, self.pw[k] * self.relief * t / 3600.0

    def orbit(self, radius: float, turns: float) -> tuple[float, float, float]:
        """(longueur m, durée s, énergie Wh) d'une orbite de « turns » tours de rayon « radius » : le cercle parcouru
        dans toutes les directions, vent compris, plus l'entrée en orbite (mesurée dans la simulation : environ un
        rayon de plus)."""
        if radius <= 0 or turns <= 0:
            return 0.0, 0.0, 0.0
        L = 2 * math.pi * radius * turns + radius                # + entrée : du point de passage jusqu'au cercle
        dl = L / self.N
        t = sum(dl / g for g in self.gs)
        e = sum(p * dl / g for p, g in zip(self.pw, self.gs)) * self.relief / 3600.0
        return L, t, e

    def rtl_need(self, q, home) -> float:
        """Énergie (Wh) sous laquelle le drone, en q, déclencherait son retour automatique."""
        dx, dz = home[0] - q[0], home[1] - q[1]
        L = math.hypot(dx, dz)
        if L < 1.0:
            return self.p_cruise * 90.0 / 3600.0 * 1.2 + self.reserve + self.land_e
        k = self._k(dx, dz)
        return self.pw[k] * (L / self.gs[k] + 90.0) / 3600.0 * 1.2 + self.reserve + self.land_e

    def reach(self, home, bearing_k: int) -> float:
        """Distance la plus grande atteignable (aller simple) dans la direction k, batterie pleine."""
        a = 2 * math.pi * bearing_k / self.N
        ux, uz = math.cos(a), math.sin(a)
        lo, hi = 0.0, 40000.0
        for _ in range(24):
            mid = (lo + hi) / 2
            q = (home[0] + ux * mid, home[1] + uz * mid)
            _, _, e_out = self.leg(home, q)
            if self.cap - self.takeoff_e - e_out - self.rtl_need(q, home) >= self.margin_e:
                lo = mid
            else:
                hi = mid
        return lo


class Craft:
    """Ce que le calcul retient d'un drone : base, vitesse, durée d'une sortie, bande thermique."""

    def __init__(self, d, fleet, sim, cfg: dict, did: str | None = None, home=None):
        w = sim.world
        m = d.m
        self.id = did or d.id
        self.role, self.fixed = m.role, m.fixed_wing
        self.home = tuple(home or getattr(d, "base_home", d.home))
        ground = w.height_at(*self.home)
        temp = sim.weather.temperature
        rho = air_density(ground + m.mission_agl, temp)
        mass = m.mass_empty + m.payload_count * m.payload_unit_kg
        # vent du moment : vitesse sol et puissance moyennées sur les directions (les passes vont dans tous les sens) ;
        # un multirotor tient sa vitesse sol en forçant face au vent, une aile volante garde sa vitesse air
        wx, wz = design_wind(sim.weather, float(cfg.get("marge_vent", 1.0)))
        relief = float(cfg.get("marge_relief", 1.1))            # suivi du relief : montées
        inv = pw = 0.0
        worst, p_worst = 0.0, 0.0                                # retour face au vent : énergie par mètre la plus forte
        for k in range(16):
            a = 2 * math.pi * k / 16
            gs, va = ground_speed(m, rho, wx, wz, math.cos(a), math.sin(a))
            p = m.power(mass, va, rho)
            inv += 1.0 / gs
            pw += p / gs
            if p / gs > worst:
                worst, p_worst = p / gs, p
        self.v = 16.0 / inv                                      # moyenne harmonique : temps juste sur un aller-retour
        self.power = pw / inv * relief
        self.wind = math.hypot(wx, wz)
        cap = m.energy_wh * cold_factor(temp)
        # même règle que le retour automatique embarqué (Drone.rtl_need_wh) : une sortie s'arrête quand l'énergie restante
        # tombe sous 1,2 × (retour + 90 s) + 10 % ; marge en plus ; montée au départ. Contrainte d'une sortie :
        # vol jusqu'ici + back_k × retour <= t_max
        # le retour est compté face au vent (cas le plus défavorable, la base peut être sous le vent) ; t_max et back_k
        # sont en secondes de vol « moyen » (puissance et vitesse moyennées sur les directions)
        self.back_k = 1.2 * worst / (pw / 16.0)
        marge = float(cfg.get("marge_batterie", 0.04))
        self.t_max = max(60.0, cap * (0.9 - marge) * 3600.0 / self.power - 1.2 * 90.0 * p_worst * relief / self.power
                         - float(cfg.get("montee_s", 60)))
        self.swap = float(getattr(d, "swap_s", 120))
        self.agl = m.mission_agl
        th = m.sensors.get("thermique")
        self.swath = 0.0
        if th:
            fx = math.radians(th.get("champ_deg", [55, 35])[0])
            p = abs(float(th.get("inclinaison_deg", -45)))
            slant = self.agl / math.sin(math.radians(max(p, 10.0)))
            self.swath = 2 * slant * math.tan(fx / 2) * float(cfg.get("recouvrement", 0.8))
        cam = m.sensors.get("camera")
        self.smoke = bool(cam) and self.fixed and float(cam.get("portee_fumee_km", 0)) >= 10
        # bout de ligne : demi-tour (aile volante) ou arrêt et relance (multirotor)
        if self.fixed:
            r = self.v * self.v / (G * math.tan(m.bank_max))
            self.turn_s = (math.pi - 2) * r / self.v
        else:
            r = 0.0
            self.turn_s = self.v / max(m.accel, 0.5)
        self.turn_r = r
        self.post = getattr(d, "post", None)
        # orbite aux points de guet : la caméra fumée regarde devant l'aile, un tour complet balaie tout l'horizon
        turns = float(cfg.get("guet_orbite_tours", 1))
        self.orbit_r = max(m.orbit_r, 1.5 * m.turn_radius(m.cruise_airspeed(rho))) if self.smoke and turns > 0 else 0.0
        self.orbit_turns = turns if self.orbit_r > 0 else 0.0
        self.em = EnergyModel(m, mass, rho, cap, (wx, wz), cfg, self.turn_s)
        self.orbit_s = self.em.orbit(self.orbit_r, self.orbit_turns)[1]
        self.reach_dir = np.array([self.em.reach(self.home, k) for k in range(EnergyModel.N)])
        self.reach_m = float(self.reach_dir.max())

    def reach_mask(self, X, Z) -> np.ndarray:
        """Points (tableaux X, Z) atteignables batterie pleine, selon la direction depuis la base (vent)."""
        X, Z = np.asarray(X, float), np.asarray(Z, float)
        dx, dz = X - self.home[0], Z - self.home[1]
        k = np.round(np.arctan2(dz, dx) / (2 * np.pi) * EnergyModel.N).astype(int) % EnergyModel.N
        return np.hypot(dx, dz) <= self.reach_dir[k] * 0.95

    def reach_ok(self, p) -> bool:
        return bool(self.reach_mask([p[0]], [p[1]])[0])


def task_work(task: dict, c: "Craft") -> float:
    """Durée (s) passée sur une tâche, hors trajet pour y aller : lignes, demi-tours, orbite de guet."""
    w = seg_len(task["path"]) / c.v + task["turns"] * c.turn_s
    return w + (c.orbit_s if task.get("orbit") else 0.0)


class Route:
    """Circuit d'un drone : suite de tâches (point de guet ou secteur balayé), découpée en sorties."""

    def __init__(self, c: Craft):
        self.c = c
        self.tasks: list[dict] = []
        self.lots = 1                                            # rotation : lots de secteurs (un par cycle de guet)

    def _prep(self, task: dict):
        """Jambes internes d'une tâche (durée, énergie, longueur) et seuil de retour à chaque point : en cache."""
        c = self.c
        cache = task.setdefault("_em", {})
        if c.id in cache:
            return cache[c.id]
        em, path = c.em, task["path"]
        if task["kind"] == "thermique":                          # demi-tour en bout de passe
            xt, xe = [em.turn_s] * len(path), [em.turn_e] * len(path)
        elif task["kind"] == "guet" and task.get("orbit"):      # tour d'horizon en orbite sur le point
            _, ot, oe = em.orbit(task["orbit"], task.get("orbit_turns", 1.0))
            xt, xe = [ot] * len(path), [oe] * len(path)
        else:
            xt, xe = [0.0] * len(path), [0.0] * len(path)
        dL, dt, de = [0.0], [xt[0]], [xe[0]]
        for j, (p, q) in enumerate(zip(path, path[1:]), 1):
            L, t, e = em.leg(p, q)
            dL.append(L); dt.append(t + xt[j]); de.append(e + xe[j])
        rtl = [em.rtl_need(p, c.home) for p in path]
        cache[c.id] = (dL, dt, de, rtl, xt, xe)
        return cache[c.id]

    def simulate(self, keep_path: bool = False, times: bool = False, legs: bool = False) -> dict:
        """Cycle du circuit, sortie par sortie, avec le modèle d'énergie commun (EnergyModel) : chaque sortie part
        batterie pleine, prend les points tant que le drone reste au-dessus de son seuil de retour, rentre, change de
        batterie. Un point inaccessible même batterie pleine est sauté (compté dans « skipped »)."""
        c = self.c
        em, home = c.em, c.home
        total = dist = 0.0
        sorties, cur = [], None
        e, pos, got, nsort, skipped = None, home, 0, 0, 0
        arrive = [None] * len(self.tasks)                        # instant où la tâche est terminée (s depuis le départ)
        transit = [] if legs else None                           # jambes hors balayage : départ, entre tâches, retours
        for ti, task in enumerate(self.tasks):
            path = task["path"]
            dL, dt, de, rtl, xt, xe = self._prep(task)
            orb = task.get("orbit") or 0.0
            j = 0
            while j < len(path):
                if e is None:                                    # nouvelle sortie, batterie pleine
                    e, pos, got = em.cap - em.takeoff_e, home, 0
                    cur = [home] if keep_path else None
                q = path[j]
                inner = j > 0 and pos is path[j - 1]
                if inner:                                        # suite de la tâche : jambe en cache
                    L, t, need = dL[j], dt[j], de[j]
                else:
                    L, t, need = em.leg(pos, q)
                    t, need = t + xt[j], need + xe[j]
                if e - need - rtl[j] < em.margin_e:
                    if got == 0:                                 # même batterie pleine : hors de portée, sauté
                        skipped += 1
                        j += 1
                        e = None
                        continue
                    Lb, tb, _ = em.leg(pos, home)                # retour, atterrissage, échange de batterie
                    if legs:
                        transit.append((pos, home))
                    total += tb + em.land_s + c.swap
                    dist += Lb
                    nsort += 1
                    if keep_path:
                        cur.append(home)
                        sorties.append(cur)
                    e = None
                    continue
                if got == 0:
                    total += em.takeoff_s
                if legs and not inner:
                    transit.append((pos, q))
                e -= need
                total += t
                dist += L
                pos = q
                got += 1
                j += 1
                if j == len(path):
                    arrive[ti] = total
                if keep_path:
                    cur.append((q[0], q[1], orb) if orb else q)
        if e is not None and got:
            Lb, tb, _ = em.leg(pos, home)
            if legs:
                transit.append((pos, home))
            total += tb + em.land_s
            dist += Lb
            nsort += 1
            if keep_path:
                cur.append(home)
                sorties.append(cur)
        total += c.swap if nsort else 0.0                        # batterie échangée avant le cycle suivant
        out = {"cycle_s": total, "swaps": max(0, nsort - 1), "km": dist / 1000, "skipped": skipped}
        if times:
            out["arrive"] = arrive
        if legs:
            out["legs"] = transit
        if keep_path:
            # point de guet : [x, z, rayon d'orbite]
            out["sorties"] = [[[round(p[0], 1), round(p[1], 1)] + ([round(p[2], 1)] if len(p) > 2 else []) for p in s]
                              for s in sorties if len(s) > 2]
        return out

    def two_opt(self, rounds: int = 3) -> None:
        """Ordre des tâches amélioré (2-opt sur les distances entre tâches, base comprise)."""
        n = len(self.tasks)
        if n < 4:
            return
        h = self.c.home

        def a(i):
            return self.tasks[i]["path"][0] if i < n else h

        def b(i):
            return self.tasks[i]["path"][-1] if i >= 0 else h

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        for _ in range(rounds):
            better = False
            for i in range(0, n - 1):
                for j in range(i + 1, n):
                    # arc (i-1 -> i) et (j -> j+1) remplacés par (i-1 -> j) et (i -> j+1), segment i..j inversé
                    old = dd(b(i - 1), a(i)) + dd(b(j), a(j + 1))
                    new = dd(b(i - 1), self.tasks[j]["path"][0]) + dd(self.tasks[i]["path"][-1], a(j + 1))
                    if new < old - 1.0:
                        self.tasks[i:j + 1] = self.tasks[i:j + 1][::-1]
                        better = True
            if not better:
                break


# ======================================================================= planificateur
class Planner:
    def __init__(self, cov, crafts: list[Craft], cfg: dict):
        self.cov, self.sim, self.world = cov, cov.sim, cov.world
        self.crafts = crafts
        self.cfg = cfg
        self.sector_m = float(cfg.get("secteur_m", 1000))
        self.guet_m = float(cfg.get("guet_maille_m", 3000))
        self.guet_range = float(cfg.get("guet_portee_m", 6000))
        self.smoke_h = float(cfg.get("fumee_hauteur_m", 85))
        self.part = float(cfg.get("part_thermique", 0.3))
        r0, c0, r1, c1 = cov.window
        self.r0, self.c0 = r0, c0
        self.forest = cov.labels > 0
        w = self.world
        self.X0, self.Z0 = w.x0 + c0 * w.cell, w.z0 + r0 * w.cell     # coin de la fenêtre
        self._dil: dict[float, np.ndarray] = {}
        self._sweeps: dict[tuple, list] = {}

    # ------------------------------------------------------------- secteurs
    def sectors(self) -> list[dict]:
        w, s = self.world, self.sector_m
        k = max(1, int(round(s / w.cell)))
        h, wd = self.forest.shape
        risk = w.risk[self.r0:self.r0 + h, self.c0:self.c0 + wd]
        lab = self.cov.labels
        out = []
        for i in range(0, h, k):
            for j in range(0, wd, k):
                f = self.forest[i:i + k, j:j + k]
                n = int(f.sum())
                if n * w.cell * w.cell < 1e4:                # moins d'un hectare
                    continue
                x0, z0 = self.X0 + j * w.cell, self.Z0 + i * w.cell
                x1, z1 = x0 + f.shape[1] * w.cell, z0 + f.shape[0] * w.cell
                rr, cc = np.nonzero(f)
                cx = float(x0 + (cc.mean() + 0.5) * w.cell)
                cz = float(z0 + (rr.mean() + 0.5) * w.cell)
                ms = lab[i:i + k, j:j + k][f]
                out.append({"id": f"S{len(out) + 1}", "i": i, "j": j, "k": k,
                            "poly": [(x0, z0), (x1, z0), (x1, z1), (x0, z1)], "center": (cx, cz),
                            "shape": self._forest_shape(f, x0, z0),
                            "forest_ha": n * w.cell * w.cell / 1e4, "forest_frac": n / f.size,
                            "risk": float(risk[i:i + k, j:j + k][f].sum()),
                            "massif": self.cov.massif_ids[int(np.bincount(ms).argmax())],
                            "wide": (rr.max() - rr.min()) <= (cc.max() - cc.min())})
        tot = sum(x["risk"] for x in out) or 1.0
        area = sum(x["forest_ha"] for x in out) or 1.0
        for x in out:
            x["risk_share"] = x["risk"] / tot
            x["risk_density"] = x["risk_share"] / (x["forest_ha"] / area)    # 1 = moyenne de la zone
        return out

    def _forest_shape(self, f: np.ndarray, x0: float, z0: float) -> list:
        """Contours de la forêt d'un secteur (anneaux de points x, z), pour la carte : un secteur presque vide n'est pas
        dessiné comme un carré plein."""
        cell = self.world.cell
        m = cv2.resize(f.astype(np.uint8), (f.shape[1] * 2, f.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        m = cv2.copyMakeBorder(m, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        rings = []
        for cn in cnts:
            if cv2.contourArea(cn) < 4:                                 # moins d'une maille de forêt
                continue
            cn = cv2.approxPolyDP(cn, 1.0, True)
            if len(cn) < 3:
                continue
            rings.append([(round(x0 + (q[0][0] - 0.5) * cell / 2), round(z0 + (q[0][1] - 0.5) * cell / 2)) for q in cn])
        return rings

    def thermal_order(self, sectors: list[dict]) -> list[dict]:
        """Secteurs balayés en thermique de jour, dans l'ordre de priorité. « thermique_priorite » = « foret » (défaut) :
        les secteurs les plus boisés d'abord (par tranches de 10 % de forêt), le risque de départ de feu ne départage que
        deux secteurs aussi boisés ; les secteurs à moins de « thermique_foret_min » de forêt (lisières, bosquets épars)
        ne sont pas balayés de jour (le guet fumée les surveille). « risque » : densité de risque d'abord (ancien choix)."""
        if self.cfg.get("thermique_priorite", "foret") == "risque":
            order = sorted(sectors, key=lambda s: -s["risk_density"])
        else:
            fmin = float(self.cfg.get("thermique_foret_min", 0.25))
            order = sorted((s for s in sectors if s["forest_frac"] >= fmin),
                           key=lambda s: (-round(10 * s["forest_frac"]), -s["risk_density"]))
        self._th_rank = {s["id"]: k for k, s in enumerate(order)}
        return order

    def compact_guet(self, routes: dict, tol: float | None = None, budget_s: float = 2.0) -> int:
        """Points de guet regroupés par Sentinelle : un point change de Sentinelle (ou deux points sont échangés) tant que
        la somme des cycles baisse, le cycle le plus long n'augmentant pas de plus de tol (« guet_regroupement_tol », 8 %).
        Évite les circuits en éventail
        (base au bord de la zone) qui traversent toute la zone et croisent ceux des autres Sentinelles."""
        ids = [cid for cid, r in routes.items() if r.c.smoke]
        if len(ids) < 2:
            return 0
        if tol is None:
            tol = float(self.cfg.get("guet_regroupement_tol", 0.08))
        t0 = time.perf_counter()
        cyc = {cid: routes[cid].simulate()["cycle_s"] for cid in ids}
        cap = max(cyc.values()) * (1.0 + tol)

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        def insert(B, t):
            seq = [B.c.home] + [x["path"][0] for x in B.tasks] + [B.c.home]
            k = min(range(len(seq) - 1), key=lambda k: dd(seq[k], t["path"][0]) + dd(t["path"][0], seq[k + 1]) - dd(seq[k], seq[k + 1]))
            return B.tasks[:k] + [t] + B.tasks[k:]

        def try_set(a, na, b, nb):
            ra, rb = Route(routes[a].c), Route(routes[b].c)
            ra.tasks, rb.tasks = na, nb
            ra.two_opt(); rb.two_opt()
            va, vb = ra.simulate()["cycle_s"], rb.simulate()["cycle_s"]
            return ra.tasks, rb.tasks, va, vb

        moves, improved = 0, True
        while improved and time.perf_counter() - t0 < budget_s:
            improved = False
            for a in ids:
                A = routes[a]
                for i, t in enumerate(list(A.tasks)):
                    if time.perf_counter() - t0 > budget_s or i >= len(A.tasks) or A.tasks[i] is not t:
                        break
                    best = None
                    for b in ids:
                        if b == a or not routes[b].c.reach_ok(t["path"][0]):
                            continue
                        B = routes[b]
                        trials = []
                        if len(A.tasks) > 1:
                            trials.append((A.tasks[:i] + A.tasks[i + 1:], insert(B, t)))
                        near = sorted(range(len(B.tasks)), key=lambda k: dd(B.tasks[k]["path"][0], t["path"][0]))[:3]
                        for k in near:
                            x = B.tasks[k]
                            if x["kind"] != "guet" or not A.c.reach_ok(x["path"][0]):
                                continue
                            trials.append((A.tasks[:i] + [x] + A.tasks[i + 1:], B.tasks[:k] + [t] + B.tasks[k + 1:]))
                        for na, nb in trials:
                            na, nb, va, vb = try_set(a, na, b, nb)
                            if max(va, vb) > cap:
                                continue
                            gain = cyc[a] + cyc[b] - va - vb
                            if gain > 1.0 and (best is None or gain > best[0]):
                                best = (gain, b, na, nb, va, vb)
                    if best is not None:
                        _, b, na, nb, va, vb = best
                        routes[a].tasks, routes[b].tasks = na, nb
                        cyc[a], cyc[b] = va, vb
                        moves += 1
                        improved = True
                        break
        return moves

    def _dilated(self, step: float) -> np.ndarray:
        if step not in self._dil:
            rad = max(0, int(round(step / 2 / self.world.cell)) - 1)
            ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rad + 1, 2 * rad + 1))
            self._dil[step] = cv2.dilate(self.forest.astype(np.uint8), ker) > 0
        return self._dil[step]

    def sweeps(self, sec: dict, step: float, turn_r: float = 0.0) -> list:
        """Quatre trajectoires de balayage du secteur, lignes espacées de `step` (le long du plus grand côté de la forêt) ;
        turn_r : rayon de virage de l'avion (lignes sautées si deux lignes voisines sont à moins de 2 turn_r)."""
        k = max(1, math.ceil(2 * turn_r / step - 1e-6)) if step > 0 else 1
        key = (sec["id"], round(step, 1), k)
        if key not in self._sweeps:
            w = self.world
            ang = 0.0 if sec["wide"] else math.pi / 2
            cells = grid_cells(sec["poly"], step, ang)
            dil = self._dilated(step)
            keep = []
            for c in cells:
                rr = int((c[1] - self.Z0) // w.cell)
                cc = int((c[0] - self.X0) // w.cell)
                if 0 <= rr < dil.shape[0] and 0 <= cc < dil.shape[1] and dil[rr, cc]:
                    keep.append(c)
            if not keep:
                keep = [(sec["center"][0], sec["center"][1], 0, 0)]
            vs = sweep_variants(keep, k)
            lanes = len({c[2] for c in keep})
            self._sweeps[key] = [(v, lanes) for v in vs]
        return self._sweeps[key]

    def sector_task(self, sec: dict, c: Craft, start) -> dict:
        best, bl = None, math.inf
        for v, lanes in self.sweeps(sec, c.swath, c.turn_r):
            L = math.hypot(v[0][0] - start[0], v[0][1] - start[1]) + seg_len(v)
            if L < bl:
                best, bl = (v, lanes), L
        v, lanes = best
        return {"kind": "thermique", "sector": sec["id"], "path": list(v), "turns": 2 * max(lanes - 1, 0)}

    # ------------------------------------------------------------- guet fumée
    def guet_points(self) -> tuple[list[tuple[float, float]], float, np.ndarray]:
        """Points de guet et part de la forêt d'où un panache naissant est visible (relief compris)."""
        w = self.world
        coarse = max(1, int(round(150 / w.cell)))                 # cibles : mailles de 150 m
        h, wd = self.forest.shape
        H, W = -(-h // coarse), -(-wd // coarse)
        pad = np.zeros((H * coarse, W * coarse), bool)
        pad[:h, :wd] = self.forest
        cnt = pad.reshape(H, coarse, W, coarse).sum(axis=(1, 3))
        ti, tj = np.nonzero(cnt > 0)
        tx = self.X0 + (tj + 0.5) * coarse * w.cell
        tz = self.Z0 + (ti + 0.5) * coarse * w.cell
        tw = cnt[ti, tj].astype(float)
        tg = np.array([w.height_at(x, z) for x, z in zip(tx, tz)]) + self.smoke_h
        rk = np.zeros((H * coarse, W * coarse))
        rk[:h, :wd] = w.risk[self.r0:self.r0 + h, self.c0:self.c0 + wd] * self.forest
        tr = rk.reshape(H, coarse, W, coarse).sum(axis=(1, 3))[ti, tj]     # risque de départ de feu de chaque cible
        seen = np.zeros(len(tx), bool)
        own = np.full(len(tx), -1)                                # point qui voit la cible le premier
        pts: list[tuple[float, float]] = []
        agl = 120.0

        def add(px, pz):
            pts.append((float(px), float(pz)))
            h0 = w.height_at(px, pz) + agl
            near = np.flatnonzero((np.hypot(tx - px, tz - pz) <= self.guet_range) & ~seen)
            if len(near):
                got = near[visible_from(w, px, pz, h0, tx[near], tz[near], tg[near])]
                seen[got] = True
                own[got] = len(pts) - 1

        def lattice(step, mask_fn, min_w):
            k = max(1, int(round(step / w.cell)))
            for i in range(0, h, k):
                for j in range(0, wd, k):
                    sel = (ti * coarse >= i) & (ti * coarse < i + k) & (tj * coarse >= j) & (tj * coarse < j + k) & mask_fn()
                    if tw[sel].sum() * w.cell * w.cell / 1e4 >= min_w:
                        add(np.average(tx[sel], weights=tw[sel]), np.average(tz[sel], weights=tw[sel]))

        # chaque point fait un tour d'horizon complet (orbite) : un point n'est placé que s'il voit au moins 20 ha de forêt
        # qu'aucun point déjà placé ne voit
        lattice(self.guet_m, lambda: ~seen, 20.0)
        for step in (self.guet_m / 2, self.guet_m / 4):           # le relief cache de la forêt : points ajoutés
            lattice(step, lambda: ~seen, 10.0)
        cov = float(tw[seen].sum() / max(tw.sum(), 1e-9))
        # part du risque de la zone que chaque point surveille (piste c : repassages sur les points les plus exposés)
        gw = np.bincount(own[own >= 0], weights=tr[own >= 0], minlength=len(pts)) / max(float(tr.sum()), 1e-9)
        self.guet_w = {p: float(x) for p, x in zip(pts, gw)}
        return pts, cov, np.stack([tx, tz, tw, seen.astype(float)], 1)

    # ------------------------------------------------------------- répartition
    def assign(self, crafts: list[Craft], items: list[dict], task_of, limit=None, short=None, cap_t=math.inf) -> dict[str, Route]:
        """Plus proche voisin en parallèle : le drone le moins chargé prend la tâche qui lui coûte le moins de temps.
        task_of(item, craft, position) -> tâche ; limit(craft, temps) -> faux si le drone ne prend plus rien.
        short : drones à court rayon d'action (multirotors), servis en premier jusqu'à cap_t secondes : les autres ne
        prennent pas les tâches qu'un drone à court rayon encore disponible peut atteindre."""
        short = set(short or ())
        routes = {c.id: Route(c) for c in crafts}
        state = {c.id: {"t": 0.0, "pos": c.home, "flight": 0.0} for c in crafts}
        left = list(range(len(items)))
        centers = np.array([it["center"] for it in items]) if items else np.zeros((0, 2))
        reach = {c.id: c.reach_mask(centers[:, 0], centers[:, 1]) if len(items) else np.zeros(0, bool) for c in crafts}
        active = {c.id for c in crafts}
        while left and active:
            cid = min(active, key=lambda k: (state[k]["t"], k))      # ex aequo : ordre fixe (plan reproductible)
            c, st = next(x for x in crafts if x.id == cid), state[cid]
            if cid in short:
                cand = [i for i in left if reach[cid][i]]
            else:
                kept = [reach[k] for k in active if k in short]
                held = np.any(kept, axis=0) if kept else None
                cand = [i for i in left if reach[cid][i] and (held is None or not held[i])]
                if not cand and held is not None:                # rien d'autre à faire : il aide quand même
                    cand = [i for i in left if reach[cid][i]]
            if not cand:
                active.discard(cid)
                continue
            ca = np.array(cand)
            d = np.hypot(centers[ca, 0] - st["pos"][0], centers[ca, 1] - st["pos"][1])
            best, bc = None, math.inf
            for i in ca[np.argsort(d)[:12]]:
                task = task_of(items[i], c, st["pos"])
                p0 = task["path"][0]
                go = math.hypot(p0[0] - st["pos"][0], p0[1] - st["pos"][1])
                work = task_work(task, c)
                back = math.hypot(task["path"][-1][0] - c.home[0], task["path"][-1][1] - c.home[1])
                cost = go / c.v + work
                if st["flight"] > 0 and st["flight"] + cost + c.back_k * back / c.v > c.t_max:   # changement de batterie d'abord
                    hb = math.hypot(st["pos"][0] - c.home[0], st["pos"][1] - c.home[1])
                    cost = hb / c.v + c.swap + math.hypot(p0[0] - c.home[0], p0[1] - c.home[1]) / c.v + work
                if cost < bc:
                    best, bc = (int(i), task), cost
            i, task = best
            if (limit is not None and not limit(c, st["t"] + bc)) or (cid in short and st["t"] + bc > cap_t):
                active.discard(cid)
                continue
            routes[cid].tasks.append(task)
            left.remove(i)
            p0 = task["path"][0]
            go = math.hypot(p0[0] - st["pos"][0], p0[1] - st["pos"][1])
            work = task_work(task, c)
            back = math.hypot(task["path"][-1][0] - c.home[0], task["path"][-1][1] - c.home[1])
            if st["flight"] > 0 and st["flight"] + go / c.v + work + c.back_k * back / c.v > c.t_max:
                st["flight"] = math.hypot(p0[0] - c.home[0], p0[1] - c.home[1]) / c.v + work
            else:
                st["flight"] += go / c.v + work
            st["t"] += bc
            st["pos"] = task["path"][-1]
        for r in routes.values():
            r.two_opt()
        return routes

    @staticmethod
    def makespan(routes: dict) -> float:
        return max((r.simulate()["cycle_s"] for r in routes.values() if r.tasks), default=0.0)

    def angular_split(self, crafts: list[Craft], items: list[dict], task_of) -> dict | None:
        """Points répartis en parts d'angle contiguës autour de la base (une par drone), pour chaque point de départ
        du découpage ; parts équilibrées par le temps estimé (aller-retour et travail sur le point) ; circuits améliorés
        (2-opt) puis rééquilibrés. None si les drones n'ont pas la même base ou si un point est hors de portée."""
        n, k = len(items), len(crafts)
        h = crafts[0].home
        if n < k or k < 2 or any(math.hypot(c.home[0] - h[0], c.home[1] - h[1]) > 200 for c in crafts):
            return None
        ang = sorted(range(n), key=lambda i: math.atan2(items[i]["center"][1] - h[1], items[i]["center"][0] - h[0]))
        c0 = crafts[0]
        est = [2 * math.hypot(items[i]["center"][0] - h[0], items[i]["center"][1] - h[1]) / c0.v
               + task_work(task_of(items[i], c0, h), c0) for i in range(n)]
        best, best_ms = None, math.inf
        for s in range(n):
            order = ang[s:] + ang[:s]
            share, parts, cur, acc = sum(est) / k, [], [], 0.0
            for i in order:
                if acc >= share * (len(parts) + 1) and len(parts) < k - 1 and cur:
                    parts.append(cur)
                    cur = []
                cur.append(i)
                acc += est[i]
            parts.append(cur)
            if len(parts) != k:
                continue
            routes = {}
            for c, part in zip(crafts, parts):
                if not all(c.reach_ok(items[i]["center"]) for i in part):
                    break
                r = Route(c)
                r.tasks = [task_of(items[i], c, h) for i in part]
                r.two_opt()
                routes[c.id] = r
            else:
                ms = self.makespan(routes)
                if ms < best_ms:
                    best, best_ms = routes, ms
        if best is not None:
            self.rebalance(best, iters=30, cand=20)
        return best

    def rebalance(self, routes: dict, iters: int = 40, cand: int = 25) -> None:
        """Déplace des tâches du circuit le plus long vers un autre circuit tant que le cycle (le plus long) raccourcit."""
        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        cyc = {k: r.simulate()["cycle_s"] for k, r in routes.items()}
        for _ in range(iters):
            a = max(cyc, key=cyc.get)
            A = routes[a]
            if len(A.tasks) < 2:
                return
            best = None
            for b, B in routes.items():
                if b == a:
                    continue
                cb = B.c
                anchor = [t["path"][0] for t in B.tasks] or [cb.home]
                # tâches de A les plus proches du circuit de B
                order = sorted(range(len(A.tasks)), key=lambda i: min(dd(A.tasks[i]["path"][0], p) for p in anchor))[:cand]
                for i in order:
                    t = A.tasks[i]
                    if not cb.reach_ok(t["path"][0]):
                        continue
                    if t["kind"] == "thermique":
                        if cb.swath <= 0:
                            continue
                        t2 = self.sector_task(self._sec_by_id[t["sector"]], cb, t["path"][0])
                    elif not cb.smoke:
                        continue
                    else:
                        t2 = t
                    seq = [cb.home] + [x["path"][0] for x in B.tasks] + [cb.home]
                    k = min(range(len(seq) - 1), key=lambda k: dd(seq[k], t2["path"][0]) + dd(t2["path"][0], seq[k + 1]) - dd(seq[k], seq[k + 1]))
                    nb = B.tasks[:k] + [t2] + B.tasks[k:]
                    na = A.tasks[:i] + A.tasks[i + 1:]
                    if t["kind"] == "guet" and self._adds_crossings(routes, a, na, b, nb):
                        continue                                  # point de guet : pas de circuits qui se croisent
                    ca = Route(A.c); ca.tasks = na
                    cbr = Route(cb); cbr.tasks = nb
                    va, vb = ca.simulate()["cycle_s"], cbr.simulate()["cycle_s"]
                    worst = max(va, vb)
                    if worst < cyc[a] - 1.0 and (best is None or worst < best[0]):
                        best = (worst, b, na, nb, va, vb)
            if best is None:
                return
            _, b, na, nb, va, vb = best
            routes[a].tasks, routes[b].tasks = na, nb
            cyc[a], cyc[b] = va, vb

    def share_idle(self, routes: dict) -> None:
        """Drone choisi resté sans tâche alors qu'il atteint la zone : il prend la tâche qui allège le plus un autre drone,
        sans allonger le cycle (chaque drone choisi a son propre circuit, sur ses propres secteurs)."""
        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        cyc = {k: r.simulate()["cycle_s"] for k, r in routes.items()}
        span = max(cyc.values(), default=0.0)
        for b, B in routes.items():
            if B.tasks:
                continue
            cb, best = B.c, None
            for a, A in routes.items():
                if a == b or len(A.tasks) < 2:
                    continue
                for i, t in enumerate(A.tasks):
                    if not cb.reach_ok(t["path"][0]):
                        continue
                    if t["kind"] == "thermique":
                        if cb.swath <= 0:
                            continue
                        t2 = self.sector_task(self._sec_by_id[t["sector"]], cb, t["path"][0])
                    elif not cb.smoke:
                        continue
                    else:
                        t2 = t
                    ca = Route(A.c); ca.tasks = A.tasks[:i] + A.tasks[i + 1:]
                    cbr = Route(cb); cbr.tasks = [t2]
                    va, vb = ca.simulate()["cycle_s"], cbr.simulate()["cycle_s"]
                    if max(va, vb) > span + 1.0 or cbr.simulate()["skipped"]:
                        continue
                    key = (max(va, vb), va)
                    if best is None or key < best[0]:
                        best = (key, a, ca.tasks, [t2], va, vb)
            if best is not None:
                _, a, na, nb, va, vb = best
                routes[a].tasks, routes[b].tasks = na, nb
                cyc[a], cyc[b] = va, vb

    # ------------------------------------------------------------- démêlage des circuits
    def _owner_raster(self):
        """Indice du secteur sous chaque maille de 25 m de la zone (-1 : hors secteur), en cache."""
        if getattr(self, "_oras", None) is None:
            res = 25.0
            secs = list(self._sec_by_id.values())
            xs = [p[0] for s in secs for p in s["poly"]]
            zs = [p[1] for s in secs for p in s["poly"]]
            x0, z0 = min(xs), min(zs)
            img = np.full((int((max(zs) - z0) / res) + 2, int((max(xs) - x0) / res) + 2), -1, np.int32)
            for k, s in enumerate(secs):
                pts = np.array([[(p[0] - x0) / res, (p[1] - z0) / res] for p in s["poly"]], np.float64)
                cv2.fillPoly(img, [np.round(pts).astype(np.int32)], k)
            self._oras = (img, x0, z0, res, [s["id"] for s in secs])
        return self._oras

    def _overflown(self, r: Route) -> dict[str, float]:
        """Secteurs survolés hors balayage (départ, trajets entre tâches, retours, orbites de guet) : {secteur: mètres}."""
        img, x0, z0, res, ids = self._owner_raster()
        xs, zs, ws = [], [], []
        for a, b in r.simulate(legs=True)["legs"]:
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            n = max(1, int(L / 40.0))
            t = (np.arange(n) + 0.5) / n
            xs.append(a[0] + (b[0] - a[0]) * t); zs.append(a[1] + (b[1] - a[1]) * t); ws.append(np.full(n, L / n))
        for task in r.tasks:
            if task["kind"] == "guet" and task.get("orbit"):
                rr, p = task["orbit"], task["path"][0]
                a = np.linspace(0, 2 * math.pi, 24, endpoint=False)
                xs.append(p[0] + rr * np.cos(a)); zs.append(p[1] + rr * np.sin(a))
                ws.append(np.full(24, 2 * math.pi * rr * task.get("orbit_turns", 1.0) / 24))
        if not xs:
            return {}
        x, z, wt = np.concatenate(xs), np.concatenate(zs), np.concatenate(ws)
        ii, jj = ((z - z0) / res).astype(int), ((x - x0) / res).astype(int)
        ok = (ii >= 0) & (ii < img.shape[0]) & (jj >= 0) & (jj < img.shape[1])
        k = np.full(len(x), -1)
        k[ok] = img[ii[ok], jj[ok]]
        sel = k >= 0
        acc = np.bincount(k[sel], weights=wt[sel], minlength=len(ids))
        return {ids[i]: float(acc[i]) for i in np.flatnonzero(acc)}

    def untangle(self, routes: dict, tol: float = 0.05, budget_s: float = 2.0) -> int:
        """Circuits démêlés : un drone survole le moins possible les secteurs balayés par un autre drone (départ, trajets
        entre ses secteurs, retours). Secteurs déplacés ou échangés entre drones tant que le critère baisse :
        somme des cycles + « demelage_poids » x temps passé au-dessus des secteurs des autres, le cycle le plus long
        n'augmentant pas de plus de tol (5 %). Renvoie le nombre de changements."""
        lam = float(self.cfg.get("demelage_poids", 2.0))
        if lam <= 0 or len([r for r in routes.values() if r.tasks]) < 2:
            return 0
        t0 = time.perf_counter()
        crafts = {cid: r.c for cid, r in routes.items()}
        owner = {t["sector"]: cid for cid, r in routes.items() for t in r.tasks if t["kind"] == "thermique"}
        cyc = {cid: r.simulate()["cycle_s"] for cid, r in routes.items()}
        cap = max(cyc.values()) * (1.0 + tol)
        over = {cid: self._overflown(r) for cid, r in routes.items()}

        def enc(cid, ov, own):
            return sum(m for s, m in ov.items() if own.get(s) not in (None, cid)) / crafts[cid].v

        def score(cy, ov, own):
            return sum(cy.values()) + lam * sum(enc(c, ov[c], own) for c in cy)

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        def insert(B, t2):
            seq = [B.c.home] + [x["path"][0] for x in B.tasks] + [B.c.home]
            k = min(range(len(seq) - 1), key=lambda k: dd(seq[k], t2["path"][0]) + dd(t2["path"][0], seq[k + 1]) - dd(seq[k], seq[k + 1]))
            return B.tasks[:k] + [t2] + B.tasks[k:]

        def can(c, t):
            return c.swath > 0 and not (self.part <= 0 and c.smoke and self._mode == "day") and c.reach_ok(t["path"][0])

        cur = score(cyc, over, owner)
        moves = 0
        improved = True
        while improved and time.perf_counter() - t0 < budget_s:
            improved = False
            # secteurs les plus survolés par les autres d'abord
            hot = sorted(owner, key=lambda s: -sum(over[c].get(s, 0.0) for c in routes if c != owner[s]))
            for s in hot:
                if time.perf_counter() - t0 > budget_s:
                    break
                a = owner[s]
                A = routes[a]
                i = next((k for k, t in enumerate(A.tasks) if t["kind"] == "thermique" and t["sector"] == s), None)
                if i is None:
                    continue
                t = A.tasks[i]
                best = None
                for b, B in routes.items():
                    if b == a or not can(B.c, t):
                        continue
                    t2 = self.sector_task(self._sec_by_id[s], B.c, t["path"][0])
                    trials = []
                    if len(A.tasks) > 1:                          # déplacement : chaque drone garde au moins une tâche
                        trials.append((A.tasks[:i] + A.tasks[i + 1:], insert(B, t2), {s: b}))
                    near = [k for k, x in enumerate(B.tasks) if x["kind"] == "thermique" and can(A.c, x)]
                    near.sort(key=lambda k: dd(B.tasks[k]["path"][0], t["path"][0]))
                    for k in near[:3]:                            # échange avec un secteur proche de l'autre drone
                        x = B.tasks[k]
                        x2 = self.sector_task(self._sec_by_id[x["sector"]], A.c, x["path"][0])
                        na = A.tasks[:i] + [x2] + A.tasks[i + 1:]
                        nb = B.tasks[:k] + [t2] + B.tasks[k + 1:]
                        trials.append((na, nb, {s: b, x["sector"]: a}))
                    for na, nb, chg in trials:
                        ra, rb = Route(A.c), Route(B.c)
                        ra.tasks, rb.tasks = na, nb
                        ra.two_opt(); rb.two_opt()
                        va, vb = ra.simulate()["cycle_s"], rb.simulate()["cycle_s"]
                        if max(va, vb) > cap:
                            continue
                        cy = dict(cyc); cy[a], cy[b] = va, vb
                        ov = dict(over); ov[a], ov[b] = self._overflown(ra), self._overflown(rb)
                        own = dict(owner); own.update(chg)
                        sc = score(cy, ov, own)
                        if sc < cur - 1.0 and (best is None or sc < best[0]):
                            best = (sc, b, ra.tasks, rb.tasks, cy, ov, own)
                if best is not None:
                    cur, b, routes[a].tasks, routes[b].tasks, cyc, over, owner = best
                    moves += 1
                    improved = True
        return moves

    def fit_sweeps(self, routes: dict) -> None:
        """Entrée et sortie de chaque balayage choisies selon la tâche précédente et la suivante (ou la base) : le drone
        sort de son dernier secteur du côté de la base au lieu de revenir vers son point d'entrée."""
        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        for r in routes.values():
            c = r.c
            for _ in range(2):
                for i, t in enumerate(r.tasks):
                    if t["kind"] != "thermique":
                        continue
                    prev = r.tasks[i - 1]["path"][-1] if i > 0 else c.home
                    nxt = r.tasks[i + 1]["path"][0] if i + 1 < len(r.tasks) else c.home
                    v = min((v for v, _ in self.sweeps(self._sec_by_id[t["sector"]], c.swath, c.turn_r)),
                            key=lambda v: dd(prev, v[0]) + seg_len(v) + dd(v[-1], nxt))
                    if list(v) != t["path"]:
                        t["path"] = list(v)
                        t.pop("_em", None)                         # jambes en cache : à recalculer

    def _wait(self, c: Craft, tasks: list) -> tuple:
        """Attente moyenne pondérée par le risque d'un circuit : un feu qui naît au hasard dans le temps près d'un point de
        guet attend Σ g² / (2 T) le passage suivant (g : intervalles entre deux passages sur le point, T : cycle), pondéré
        par la part du risque que voit le point. -> (attente × poids, cycle, intervalles par point, simulation)"""
        gw = self.guet_w
        tr = Route(c)
        tr.tasks = tasks
        s = tr.simulate(times=True)
        T = max(s["cycle_s"], 1.0)
        vis: dict = {}
        for t, a in zip(tasks, s["arrive"]):
            if t["kind"] == "guet" and a is not None:
                vis.setdefault(t["path"][0], []).append(a)
        J, gaps = 0.0, {}
        for p, ts in vis.items():
            ts.sort()
            g = [b - a for a, b in zip(ts, ts[1:])] + [T - ts[-1] + ts[0]]
            gaps[p] = (g, ts)
            J += gw.get(p, 0.0) * sum(x * x for x in g) / (2 * T)
        return J, T, gaps, s

    def risk_passes(self, routes: dict) -> dict[str, int]:
        """Piste (c) : passages selon le risque, pour que la détection dépende moins du moment où passe la Sentinelle.
        Objectif : l'attente moyenne avant le passage d'une Sentinelle, pondérée par le risque de départ de feu
        (Planner._wait), et non plus seulement le cycle le plus long. Deux étapes, tant que l'attente baisse et que le
        cycle le plus long ne dépasse pas de plus de « guet_repassage_part » (30 % par défaut) celui du plan de base
        (les zones peu exposées restent vues à chaque cycle) :
          1. un point de guet change de Sentinelle : celle qui surveille beaucoup de risque garde un circuit court, les
             points peu exposés vont aux autres ;
          2. repassage : un passage de plus (avec son orbite) au milieu du plus long intervalle d'un point exposé, là où
             le détour est le plus court.
        Les échanges gloutons peuvent fermer la porte aux repassages : le calcul est fait avec et sans l'étape 1, et
        l'attente la plus courte est gardée. -> nombre de repassages par drone."""
        extra = float(self.cfg.get("guet_repassage_part", 0.3))
        sent = {k: r for k, r in routes.items() if r.c.smoke and any(t["kind"] == "guet" for t in r.tasks)}
        if extra <= 0 or not getattr(self, "guet_w", None) or not sent:
            return {k: 0 for k in sent}
        cap = self.makespan(routes) * (1.0 + extra)
        base = {k: list(r.tasks) for k, r in sent.items()}
        best = None
        for exchange in (True, False):
            for k, r in sent.items():
                r.tasks = list(base[k])
            added, J = self._risk_passes(sent, cap, exchange)
            if best is None or J < best[0] - 1e-6:
                best = (J, added, {k: r.tasks for k, r in sent.items()})
        for k, r in sent.items():
            r.tasks = best[2][k]
        return best[1]

    def _adds_crossings(self, routes: dict, a: str, na: list, b: str, nb: list) -> bool:
        """Vrai si les circuits na (drone a) et nb (drone b) croisent plus les autres circuits que les circuits actuels."""
        legs = {k: self._legs_of(r.c, r.tasks) for k, r in routes.items() if r.tasks}

        def total(la, lb):
            others = [v for k, v in legs.items() if k not in (a, b)]
            return (self._crossings(la, lb) + sum(self._crossings(la, o) + self._crossings(lb, o) for o in others))
        return total(self._legs_of(routes[a].c, na), self._legs_of(routes[b].c, nb)) > total(legs.get(a, []), legs.get(b, []))

    @staticmethod
    def _legs_of(c, tasks) -> list:
        """Trajets d'un circuit entre deux tâches (base comprise), balayages exclus : pour compter les croisements."""
        pts = [c.home]
        for t in tasks:
            pts += [t["path"][0], t["path"][-1]] if len(t["path"]) > 1 else [t["path"][0]]
        pts.append(c.home)
        return [(a, b) for a, b in zip(pts, pts[1:]) if a != b]

    @staticmethod
    def _crossings(la: list, lb: list) -> int:
        def o(a, b, c):
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return sum(1 for a, b in la for c, d in lb if o(a, b, c) * o(a, b, d) < 0 and o(c, d, a) * o(c, d, b) < 0)

    def _risk_passes(self, sent: dict, cap: float, exchange: bool) -> tuple[dict, float]:
        gw = self.guet_w
        added = {k: 0 for k in sent}
        legs = {k: self._legs_of(r.c, r.tasks) for k, r in sent.items()}

        def cross_with(k, lk, skip):
            """Croisements des trajets lk (drone k) avec ceux des autres Sentinelles (hors skip)."""
            return sum(self._crossings(lk, legs[j]) for j in sent if j != k and j not in skip)

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        def slots(r, p, n=4):
            """Positions d'insertion de p dans le circuit r, par détour croissant."""
            c = r.c
            pos = []
            for i in range(len(r.tasks) + 1):
                prev = r.tasks[i - 1]["path"][-1] if i > 0 else c.home
                nxt = r.tasks[i]["path"][0] if i < len(r.tasks) else c.home
                pos.append((dd(prev, p) + dd(p, nxt) - dd(prev, nxt), i))
            return [i for _, i in sorted(pos)[:n]]

        def guet(c, p, again=False):
            t = {"kind": "guet", "path": [p], "turns": 0, "orbit": c.orbit_r, "orbit_turns": c.orbit_turns}
            if again:
                t["repassage"] = True
            return t

        cur = {k: self._wait(r.c, r.tasks) for k, r in sent.items()}
        # 1. points de guet échangés entre Sentinelles
        for _ in range(4 * sum(len(v[2]) for v in cur.values()) if exchange else 0):
            total = sum(v[0] for v in cur.values())
            best = None
            for a, A in sent.items():
                pts = [t["path"][0] for t in A.tasks if t["kind"] == "guet"]
                if len(pts) < 2:
                    continue
                for p in set(pts):
                    na = [t for t in A.tasks if not (t["kind"] == "guet" and t["path"][0] == p)]
                    wa = self._wait(A.c, na)
                    la = self._legs_of(A.c, na)
                    near_a = min((dd(p, t["path"][0]) for t in na if t["kind"] == "guet"), default=math.inf)
                    for b, B in sent.items():
                        if b == a or not B.c.reach_ok(p):
                            continue
                        near_b = min((dd(p, t["path"][0]) for t in B.tasks if t["kind"] == "guet" and t["path"][0] != p),
                                     default=0.0)
                        if near_b > 1.1 * near_a + 500.0:
                            continue                              # le point reste avec ses voisins (circuits groupés)
                        x0 = (cross_with(a, legs[a], {b}) + cross_with(b, legs[b], {a})
                              + self._crossings(legs[a], legs[b]))
                        for i in slots(B, p):
                            nb = B.tasks[:i] + [guet(B.c, p)] + B.tasks[i:]
                            lb = self._legs_of(B.c, nb)
                            if cross_with(a, la, {b}) + cross_with(b, lb, {a}) + self._crossings(la, lb) > x0:
                                continue                          # pas d'échange qui fait croiser les circuits
                            wb = self._wait(B.c, nb)
                            if wb[1] > cap or wb[3]["skipped"]:
                                continue
                            d = wa[0] + wb[0] - cur[a][0] - cur[b][0]
                            if d < -0.002 * total and (best is None or d < best[0]):
                                best = (d, a, na, wa, b, nb, wb)
            if best is None:
                break
            _, a, na, wa, b, nb, wb = best
            sent[a].tasks, sent[b].tasks = na, nb
            cur[a], cur[b] = wa, wb
            legs[a], legs[b] = self._legs_of(sent[a].c, na), self._legs_of(sent[b].c, nb)
        # 2. repassages sur les points les plus exposés
        for k, r in sent.items():
            c = r.c
            J, T, gaps, s = cur[k]
            while added[k] < 3 * len(gaps):
                arrive = s["arrive"]
                cand = sorted((p for p in gaps if gw.get(p, 0.0) > 0), key=lambda p: -gw[p] * max(gaps[p][0]) ** 2)[:6]
                best = None
                for p in cand:
                    g, ts = gaps[p]
                    j = int(np.argmax(g))
                    mid = (ts[j] + g[j] / 2) % T
                    pos = []
                    for i in range(len(r.tasks) + 1):
                        ti = next((arrive[b] for b in range(i - 1, -1, -1) if arrive[b] is not None), 0.0)
                        if abs((ti - mid + T / 2) % T - T / 2) > g[j] / 4:   # loin du milieu de l'intervalle
                            continue
                        prev = r.tasks[i - 1]["path"][-1] if i > 0 else c.home
                        nxt = r.tasks[i]["path"][0] if i < len(r.tasks) else c.home
                        pos.append((dd(prev, p) + dd(p, nxt) - dd(prev, nxt), i))
                    for _, i in sorted(pos)[:4]:
                        nt = r.tasks[:i] + [guet(c, p, True)] + r.tasks[i:]
                        w2 = self._wait(c, nt)
                        if w2[1] <= cap and w2[0] < J * 0.995 and not w2[3]["skipped"] and (best is None or w2[0] < best[1][0]):
                            best = (nt, w2)
                if best is None:
                    break
                r.tasks, (J, T, gaps, s) = best
                added[k] += 1
            cur[k] = (J, T, gaps, s)
        return added, sum(v[0] for v in cur.values())

    # ------------------------------------------------------------- plans
    def night(self, sectors: list[dict], crafts: list[Craft], fine: bool = True) -> dict[str, Route]:
        th = [c for c in crafts if c.swath > 0]
        task = lambda s, c, p: self.sector_task(s, c, p)
        short = {c.id for c in th if not c.fixed}
        if not short or len(short) == len(th):
            routes = self.assign(th, sectors, task)
        else:
            # plafond des multirotors : assez haut pour qu'ils prennent ce qu'ils peuvent, pas plus que le cycle des ailes
            lo, hi, best = 0.0, 4 * 3600.0, None
            hi = max(hi, self.makespan(self.assign(th, sectors, task, short=short)))
            for _ in range(7 if fine else 4):
                cap = (lo + hi) / 2
                routes = self.assign(th, sectors, task, short=short, cap_t=cap)
                ms_s = max((routes[k].simulate()["cycle_s"] for k in short if routes[k].tasks), default=0.0)
                ms_l = max((r.simulate()["cycle_s"] for k, r in routes.items() if k not in short and r.tasks), default=0.0)
                ms = max(ms_s, ms_l)
                if best is None or ms < best[0]:
                    best = (ms, routes)
                if ms_s < ms_l:
                    lo = cap
                else:
                    hi = cap
            routes = best[1]
        if fine:
            self.rebalance(routes, iters=30, cand=15)
            self.share_idle(routes)
            self._mode = "night"
            self.untangle(routes)
        self.fit_sweeps(routes)
        return routes

    def day(self, sectors: list[dict], gpts: list, crafts: list[Craft], fine: bool = True,
            night: dict | None = None) -> dict[str, Route]:
        sent = [c for c in crafts if c.smoke]
        others = [c for c in crafts if not c.smoke and c.swath > 0]
        if not sent:                                              # sans Sentinelle : pas de guet, thermique seul
            return self.night(sectors, crafts, fine=fine)
        items = [{"center": p} for p in gpts]
        guet = lambda it, c, p: {"kind": "guet", "path": [it["center"]], "turns": 0, "orbit": c.orbit_r, "orbit_turns": c.orbit_turns}
        routes = self.assign(sent, items, guet)
        self.rebalance(routes, iters=60, cand=46)
        alt = self.angular_split(sent, items, guet) if fine else None   # répartition plus stable : parts d'angle
        if alt is not None and self.makespan(alt) < self.makespan(routes) - 1.0:
            routes = alt
        if fine:
            self.compact_guet(routes)
        guet_max = max((r.simulate()["cycle_s"] for r in routes.values() if r.tasks), default=0.0)
        target = guet_max / max(1e-6, 1.0 - min(self.part, 0.85)) if self.part > 0 else guet_max
        # thermique de jour : secteurs les plus boisés d'abord (thermal_order), au drone qui l'ajoute au moindre coût sans
        # dépasser le cycle
        order = self.thermal_order(sectors)
        for c in others:
            routes[c.id] = Route(c)
        approx = {cid: r.simulate()["cycle_s"] for cid, r in routes.items()}
        budget_s = {c.id: (target if c.smoke else max(target, 1.0)) for c in sent + others}
        for s in order:
            best, bc = None, math.inf
            # un multirotor qui peut le prendre passe avant les Sentinelles (leur temps sert aux secteurs lointains)
            for c in sorted(sent + others, key=lambda c: c.fixed):
                if best is not None and c.fixed and not best[0].fixed:
                    break
                if c.swath <= 0 or (self.part <= 0 and c.smoke):
                    continue
                if not c.reach_ok(s["center"]):
                    continue
                r = routes[c.id]
                seq = [c.home] + [t["path"][0] for t in r.tasks] + [c.home]
                task = self.sector_task(s, c, s["center"])
                work = task_work(task, c)
                det = min(math.hypot(seq[k][0] - s["center"][0], seq[k][1] - s["center"][1])
                          + math.hypot(seq[k + 1][0] - s["center"][0], seq[k + 1][1] - s["center"][1])
                          - math.hypot(seq[k + 1][0] - seq[k][0], seq[k + 1][1] - seq[k][1]) for k in range(len(seq) - 1)) / c.v
                cost = det + work
                if approx[c.id] + cost * 1.1 <= budget_s[c.id] and cost < bc:
                    best, bc = (c, task, seq), cost
            if best is None:
                continue
            c, task, seq = best
            r = routes[c.id]
            k = min(range(len(seq) - 1), key=lambda k: math.hypot(seq[k][0] - s["center"][0], seq[k][1] - s["center"][1])
                    + math.hypot(seq[k + 1][0] - s["center"][0], seq[k + 1][1] - s["center"][1])
                    - math.hypot(seq[k + 1][0] - seq[k][0], seq[k + 1][1] - seq[k][1]))
            r.tasks.insert(k, task)
            approx[c.id] += bc
        for c in sent + others:                                   # trop long une fois les sorties comptées : on retire
            r = routes[c.id]
            r.two_opt()
            while r.tasks and r.simulate()["cycle_s"] > budget_s[c.id] * 1.03:
                th = [t for t in r.tasks if t["kind"] == "thermique"]
                if not th:
                    break
                worst = max(th, key=lambda t: self._th_rank.get(t["sector"], math.inf))
                r.tasks.remove(worst)
        # seconde passe : un drone qui a encore du temps prend les secteurs à risque restants (temps exact, sorties comprises)
        taken = {t["sector"] for r in routes.values() for t in r.tasks if t["kind"] == "thermique"}

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        def fill():
            for c in sorted(sent + others, key=lambda c: c.fixed):
                if c.swath <= 0 or (self.part <= 0 and c.smoke):
                    continue
                r = routes[c.id]
                cur = r.simulate()["cycle_s"]
                tries = 0
                for s in order:
                    if s["id"] in taken or not c.reach_ok(s["center"]):
                        continue
                    if tries >= 40 or cur > budget_s[c.id] * 0.97:
                        break
                    tries += 1
                    task = self.sector_task(s, c, s["center"])
                    seq = [c.home] + [t["path"][0] for t in r.tasks] + [c.home]
                    k = min(range(len(seq) - 1), key=lambda k: dd(seq[k], s["center"]) + dd(s["center"], seq[k + 1]) - dd(seq[k], seq[k + 1]))
                    trial = Route(c)
                    trial.tasks = r.tasks[:k] + [task] + r.tasks[k:]
                    v = trial.simulate()["cycle_s"]
                    if v <= budget_s[c.id] * 1.03:
                        r.tasks, cur = trial.tasks, v
                        taken.add(s["id"])

        fill()
        if fine:
            # le drone le plus chargé cède des tâches aux autres drones choisis tant que le cycle raccourcit (sinon, sur une
            # petite zone, le drone déjà sur place prend tout et les autres restent au sol)
            self.rebalance(routes, iters=30, cand=15)
            self.share_idle(routes)
            self._mode = "day"
            if self.untangle(routes):                             # pas de survol des secteurs des autres drones
                fill()                                            # un drone allégé reprend des secteurs à risque restants
                self.untangle(routes)
            self.fit_sweeps(routes)
            self.risk_passes(routes)                              # piste (c) : passages selon le risque
            if self.cfg.get("thermique_rotation", True):
                self.rotation(routes, sectors, crafts, target, night)
        else:
            self.fit_sweeps(routes)
        return routes

    # ------------------------------------------------------------- rotation du quadrillage thermique (jour)
    @staticmethod
    def _clone(t: dict) -> dict:
        d = dict(t)
        d["path"] = list(t["path"])
        d.pop("_em", None)
        return d

    def rotation(self, routes: dict, sectors: list[dict], crafts: list[Craft], target: float, night: dict | None) -> None:
        """Quadrillage thermique de TOUTE la forêt de jour, par rotation : chaque secteur est confié à un drone (répartition
        du plan de nuit, rééquilibrée selon le temps que le guet fumée prend aux Sentinelles), puis la liste de secteurs de
        chaque drone est découpée en lots qui tiennent dans le cycle de guet (« target ») : à chaque cycle, la Sentinelle
        refait ses points de guet dans le même ordre et balaie le lot suivant, toujours inséré au même endroit de sa tournée
        (intervalle régulier sur chaque point de guet). La forêt entière est quadrillée en « lots » cycles (« une zone
        couverte, on passe à la suivante »). Une Sentinelle dont le guet remplit presque tout le cycle (« rotation_part_min »)
        ne balaie rien : ses secteurs vont aux drones voisins. Les échanges de secteurs se font entre secteurs voisins
        (zones d'un seul tenant)."""
        th = [c for c in crafts if c.swath > 0 and not (self.part <= 0 and c.smoke)]
        if not th or not sectors:
            return
        ids = {c.id for c in th}
        if night is None or {k for k, r in night.items() if r.tasks} - ids:
            night = self.night(sectors, th)
        lists = {c.id: [self._clone(t) for t in night[c.id].tasks] if c.id in night else [] for c in th}
        guet = {cid: [self._clone(t) for t in r.tasks if t["kind"] == "guet"] for cid, r in routes.items()}
        cmap = {c.id: c for c in th}
        cap = 1.03 * target
        sec = self._sec_by_id
        cell = {sid: (x["i"] // x["k"], x["j"] // x["k"]) for sid, x in sec.items()}
        at = {v: sid for sid, v in cell.items()}
        owner = {t["sector"]: cid for cid, lst in lists.items() for t in lst}

        def dd(p, q):
            return math.hypot(p[0] - q[0], p[1] - q[1])

        def cyc(c, tasks):
            r = Route(c); r.tasks = tasks
            return r.simulate()["cycle_s"]

        def neigh(sid):
            i, j = cell[sid]
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    n = at.get((i + di, j + dj))
                    if n and n != sid:
                        yield n

        slot = {}                                                 # endroit fixe du lot dans la tournée de guet

        def slot_of(c, g):
            if c.id not in slot:
                pts = [sec[t["sector"]]["center"] for t in lists[c.id]] or [c.home]
                m = (sum(q[0] for q in pts) / len(pts), sum(q[1] for q in pts) / len(pts))
                slot[c.id] = min(range(len(g) + 1), key=lambda k: dd(g[k - 1]["path"][-1] if k else c.home, m)
                                 + dd(m, g[k]["path"][0] if k < len(g) else c.home)
                                 - dd(g[k - 1]["path"][-1] if k else c.home, g[k]["path"][0] if k < len(g) else c.home))
            return slot[c.id]

        def build_lot(c, g, chunk):
            if not g or not chunk:
                return list(g) + list(chunk)
            k = slot_of(c, g)
            return g[:k] + list(chunk) + g[k:]

        def pack(cid, tasks):
            """Lots du drone et durée du quadrillage complet (simulation exacte)."""
            c, g = cmap[cid], guet.get(cid) or []
            if not g:
                return [list(tasks)], (cyc(c, list(tasks)) if tasks else 0.0)
            lots, cur, total, prev = [], [], 0.0, 0.0
            for t in tasks:
                v = cyc(c, build_lot(c, g, cur + [t]))
                if cur and v > cap:
                    lots.append(cur); total += prev
                    cur, v = [], cyc(c, build_lot(c, g, [t]))
                cur.append(t)
                prev = v
            if cur:
                lots.append(cur); total += prev
            return lots, total

        def insert_at(lst, cb, t2):
            seq = [cb.home] + [x["path"][0] for x in lst] + [cb.home]
            k = min(range(len(seq) - 1), key=lambda k: dd(seq[k], t2["path"][0]) + dd(t2["path"][0], seq[k + 1]) - dd(seq[k], seq[k + 1]))
            return lst[:k] + [t2] + lst[k:], (dd(seq[k], t2["path"][0]) + dd(t2["path"][0], seq[k + 1]) - dd(seq[k], seq[k + 1])) / cb.v

        gtime = {cid: (cyc(cmap[cid], guet[cid]) if guet.get(cid) else 0.0) for cid in lists}
        room = {cid: cap - gtime[cid] for cid in lists}           # temps de thermique par cycle de guet
        busy = {cid for cid in lists if guet.get(cid) and room[cid] < float(self.cfg.get("rotation_part_min", 0.2)) * target}
        if len(busy) == len(lists):
            busy = set()
        kf = {cid: 1.0 for cid in lists}                          # recalage de l'estimation sur le découpage exact
        th_t = {cid: (cyc(cmap[cid], t) if t else 0.0) for cid, t in lists.items()}   # thermique seul, sorties comprises

        def est(cid, tt, n):
            """Durée estimée du quadrillage complet : thermique + un tour de guet par lot ; un lot tient autant de secteurs
            que le temps libre du cycle en laisse passer (au moins un)."""
            if not guet.get(cid) or n == 0:
                return tt
            per = max(1, int(room[cid] / max(tt / n, 1.0)))
            return (tt + math.ceil(n / per) * gtime[cid]) * kf[cid]

        F = {cid: est(cid, th_t[cid], len(lists[cid])) for cid in lists if cid not in busy}

        def give(t, b):                                           # secteur t confié au drone b (estimation mise à jour)
            cb = cmap[b]
            t2 = self.sector_task(sec[t["sector"]], cb, t["path"][0])
            nb, det = insert_at(lists[b], cb, t2)
            th_t[b] += det + task_work(t2, cb)
            lists[b] = nb
            owner[t["sector"]] = b
            F[b] = est(b, th_t[b], len(nb))

        # secteurs des Sentinelles occupées au guet : repris de proche en proche par les drones voisins
        todo = {t["sector"]: t for a in busy for t in lists[a]}
        for a in busy:
            lists[a] = []
        while todo:
            front = [sid for sid in todo if any(owner.get(n) in F for n in neigh(sid))]
            pick = front or list(todo)
            for sid in pick:
                t = todo.pop(sid)
                cand = {owner[n] for n in neigh(sid) if owner.get(n) in F} or set(F)
                cand = [b for b in cand if cmap[b].reach_ok(t["path"][0])]
                if not cand:
                    continue
                b = min(cand, key=lambda b: F[b])
                give(t, b)

        def exact():
            for cid in F:
                th_t[cid] = cyc(cmap[cid], lists[cid]) if lists[cid] else 0.0
                kf[cid] = 1.0
                if guet.get(cid) and lists[cid]:
                    e = est(cid, th_t[cid], len(lists[cid]))
                    kf[cid] = max(1.0, pack(cid, lists[cid])[1] / max(e, 1.0))
                F[cid] = est(cid, th_t[cid], len(lists[cid]))

        # rééquilibrage : le drone le plus long cède un secteur de sa frontière au voisin qui en profite le plus ;
        # estimation rapide, recalée sur la simulation exacte entre deux tours
        t0 = time.perf_counter()
        budget = float(self.cfg.get("rotation_budget_s", 4.0))
        for rnd in range(4):
            exact()
            if time.perf_counter() - t0 > budget:
                break
            for _ in range(5000):
                if time.perf_counter() - t0 > budget * (rnd + 1) / 4:
                    break
                a = max(F, key=F.get)
                la, ca = lists[a], cmap[a]
                if len(la) < 2:
                    break
                best = None
                for i, t in enumerate(la):
                    nb_own = {owner.get(n) for n in neigh(t["sector"])} - {a, None}
                    nb_own = {b for b in nb_own if b in F}
                    if not nb_own:
                        continue
                    prev = la[i - 1]["path"][-1] if i else ca.home
                    nxt = la[i + 1]["path"][0] if i + 1 < len(la) else ca.home
                    save = (dd(prev, t["path"][0]) + dd(t["path"][-1], nxt) - dd(prev, nxt)) / ca.v + task_work(t, ca)
                    fa = est(a, th_t[a] - save, len(la) - 1)
                    for b in nb_own:
                        cb = cmap[b]
                        if not cb.reach_ok(t["path"][0]):
                            continue
                        t2 = self.sector_task(sec[t["sector"]], cb, t["path"][0])
                        _, det = insert_at(lists[b], cb, t2)
                        fb = est(b, th_t[b] + det + task_work(t2, cb), len(lists[b]) + 1)
                        if max(fa, fb) < F[a] - 1.0 and (best is None or max(fa, fb) < best[0]):
                            best = (max(fa, fb), i, b, save)
                if best is None:
                    break
                _, i, b, save = best
                t = la.pop(i)
                th_t[a] -= save
                F[a] = est(a, th_t[a], len(la))
                give(t, b)
        exact()
        # circuits : un lot par cycle de guet
        for c in th:
            r = routes.get(c.id) or Route(c)
            routes[c.id] = r
            ra = Route(c); ra.tasks = lists[c.id]; ra.two_opt()
            g = guet.get(c.id) or []
            if not ra.tasks:
                r.tasks, r.lots = [self._clone(x) for x in g], 1
                continue
            slot.pop(c.id, None)
            lots, _ = pack(c.id, ra.tasks)
            tasks = []
            for lot in lots:
                tasks += build_lot(c, [self._clone(x) for x in g], lot)
            r.tasks, r.lots = tasks, (len(lots) if g else 1)
        self.fit_sweeps(routes)

    # ------------------------------------------------------------- liaison radio et relais
    def radio(self, sectors: list[dict], gpts: list, relays: list[Craft]) -> dict:
        w, fl = self.world, self.sim.fleet
        link = Link(w, fl.radio)
        g = fl.radio.g_default
        pts = [s["center"] for s in sectors] + list(gpts)
        if not pts:
            return {"direct_pct": 100.0, "with_relays_pct": 100.0, "relays": [], "masked": []}
        P = np.array(pts)
        agl = 80.0
        th = np.array([w.height_at(x, z) for x, z in pts]) + agl
        ok = link.reach(fl.station, g, P[:, 0], P[:, 1], th, g)
        direct = ok.copy()
        placed = []
        if relays and (~ok).any():
            rg = 5.0
            k = max(1, int(round(300 / w.cell)))                  # points hauts : le plus haut de chaque pavé de 300 m
            bx, bz = fl.base
            rad = max(c.reach_m for c in relays) * 0.9
            r0 = max(0, int((bz - rad - w.z0) // w.cell))
            r1 = min(w.rows, int((bz + rad - w.z0) // w.cell))
            c0 = max(0, int((bx - rad - w.x0) // w.cell))
            c1 = min(w.cols, int((bx + rad - w.x0) // w.cell))
            dem = w.dem[r0:r1, c0:c1]
            H, W = dem.shape[0] // k, dem.shape[1] // k
            blk = dem[:H * k, :W * k].reshape(H, k, W, k).transpose(0, 2, 1, 3).reshape(H, W, k * k)
            arg = blk.argmax(axis=2)
            ii, jj = np.meshgrid(np.arange(H), np.arange(W), indexing="ij")
            rr = r0 + ii * k + arg // k
            cc = c0 + jj * k + arg % k
            cx = (w.x0 + (cc + 0.5) * w.cell).ravel()
            cz = (w.z0 + (rr + 0.5) * w.cell).ravel()
            ch = blk.max(axis=2).ravel() + 2.0
            inr = np.hypot(cx - bx, cz - bz) <= rad
            cx, cz, ch = cx[inr], cz[inr], ch[inr]
            if len(cx) > 400:                                     # les plus dominants
                top = np.argsort(-(ch - np.array([w.dem[max(0, int((z - w.z0) // w.cell) - 30):int((z - w.z0) // w.cell) + 30,
                                                          max(0, int((x - w.x0) // w.cell) - 30):int((x - w.x0) // w.cell) + 30].mean()
                                                  for x, z in zip(cx, cz)])))[:400]
                cx, cz, ch = cx[top], cz[top], ch[top]
            to_station = link.reach(fl.station, g, cx, cz, ch, rg)
            nodes = [fl.station]
            for c in relays:
                miss = np.flatnonzero(~ok)
                if not len(miss):
                    break
                # relais possible s'il joint la station ou un relais déjà posé
                linked = to_station.copy()
                for n in nodes[1:]:
                    linked |= link.reach(n, rg, cx, cz, ch, rg)
                best, gain, cover = None, 0, None
                for q in np.flatnonzero(linked):
                    cv = link.reach((cx[q], cz[q], ch[q]), rg, P[miss, 0], P[miss, 1], th[miss], g)
                    if cv.sum() > gain:
                        best, gain, cover = q, int(cv.sum()), cv
                if best is None:
                    break
                ok[miss[cover]] = True
                nodes.append((cx[best], cz[best], ch[best]))
                placed.append({"drone": c.id, "x": round(float(cx[best]), 1), "z": round(float(cz[best]), 1),
                               "alt": round(float(ch[best] - 2.0)), "links": gain,
                               "dist_km": round(math.hypot(cx[best] - bx, cz[best] - bz) / 1000, 1)})
        n = len(sectors)
        return {"direct_pct": round(100 * float(direct.mean()), 1), "with_relays_pct": round(100 * float(ok.mean()), 1),
                "relays": placed, "sector_link": ["direct" if direct[i] else "relais" if ok[i] else "masque" for i in range(n)]}

    # ------------------------------------------------------------- calcul complet
    def run(self, curve: bool = True) -> dict:
        t0 = time.perf_counter()
        w = self.world
        reach = [c for c in self.crafts if c.swath > 0]
        if reach:
            rr, cc = np.nonzero(self.forest)
            fx, fz = self.X0 + (cc + 0.5) * w.cell, self.Z0 + (rr + 0.5) * w.cell
            reach = [c for c in reach if c.reach_mask(fx, fz).any()]      # drones qui atteignent une partie de la forêt
        if reach:
            # au moins 3 secteurs par drone à caméra thermique (secteurs de 200 m au moins, « secteur_m » au plus)
            area = float(self.forest.sum()) * w.cell * w.cell
            side = math.sqrt(area / (3 * len(reach)))
            self.sector_m = max(200.0, min(self.sector_m, round(side / w.cell) * w.cell))
        sectors = self.sectors()
        self._sec_by_id = {s["id"]: s for s in sectors}
        self._oras = None
        work = [c for c in self.crafts if c.swath > 0 or c.smoke]
        relays = [c for c in self.crafts if c.role == "relais"]
        gpts, guet_cov, targets = self.guet_points() if any(c.smoke for c in work) else ([], 0.0, None)
        night = self.night(sectors, work)
        day = self.day(sectors, gpts, work, night=night)
        res = {"sectors": sectors, "guet": {"points": gpts, "coverage": guet_cov, "weights": dict(getattr(self, "guet_w", {}))},
               "day": day, "night": night,
               "sector_m": self.sector_m}
        res["radio"] = self.radio(sectors, gpts, relays)
        if curve:
            res["curve"] = self.curve(sectors, gpts, work)
        res["ms"] = round((time.perf_counter() - t0) * 1000)
        return res

    def curve(self, sectors, gpts, work) -> list[dict]:
        """Durée des cycles si l'on avait 1 à N Sentinelles (mêmes autres drones) : pour décider s'il faut en ajouter."""
        fl = self.sim.fleet
        model = next((d for d in fl.drones if d.m.role == "sentinelle"), None)
        if model is None:
            return []
        others = [c for c in work if not c.smoke]
        n_max = max(6, sum(1 for c in work if c.smoke) + 2)
        out = []
        for n in range(0, n_max + 1):
            sent = [Craft(model, fl, self.sim, self.cfg, did=f"H{k}", home=fl.base) for k in range(n)]
            crafts = sent + others
            if not crafts:
                continue
            d = self.day(sectors, gpts, crafts, fine=False)
            ng = self.night(sectors, crafts, fine=False)
            out.append({"sentinelles": n, "day_s": round(max((r.simulate()["cycle_s"] for r in d.values() if r.tasks), default=0)),
                        "night_s": round(max((r.simulate()["cycle_s"] for r in ng.values() if r.tasks), default=0)),
                        "night_cover": round(100 * self._covered(ng, sectors), 1),
                        "day_cover": 100.0 if n else round(100 * self._covered(d, sectors), 1)})   # sans Sentinelle : pas de guet
        return out

    @staticmethod
    def _covered(routes: dict, sectors: list) -> float:
        got = {t["sector"] for r in routes.values() for t in r.tasks if t["kind"] == "thermique"}
        tot = sum(s["forest_ha"] for s in sectors) or 1.0
        return sum(s["forest_ha"] for s in sectors if s["id"] in got) / tot
