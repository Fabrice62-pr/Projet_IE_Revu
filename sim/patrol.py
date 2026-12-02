"""Quadrillage des zones de patrouille : zones automatiques (dynamiques) et zones dessinées par l'opérateur.

Une zone est un polygone découpé en mailles carrées, parcourues en lignes parallèles (aller-retour). Une maille est
vérifiée quand le drone l'a survolée ; l'avancement est transmis aux cartes 2D et 3D.

Zone automatique : le rectangle de mailles qui apporte le plus par seconde de vol (risque de départ de feu x temps
écoulé depuis le dernier passage, divisé par transit + balayage), sans empiéter sur la zone d'un autre drone : s'il
empiète, il est décalé ou réduit. Zone entièrement vérifiée : le drone en choisit une nouvelle. Batterie trop basse
pour une nouvelle zone : retour à la base ; une zone interrompue est reprise aux mailles restantes.

Zone de l'opérateur (« grid_zone ») :
    patrouille     parcourue en boucle jusqu'à ce que l'opérateur rende la main ;
    intervention   parcourue une fois ; tout feu vu dedans est traité (Largueur : attaque ; autre : observation).
Une zone dessinée par-dessus une patrouille automatique est prioritaire : la patrouille retire les mailles communes.
"""
from __future__ import annotations

import math

import numpy as np

from .world.fire import BURNING

CLOSED = {"terminee", "annulee"}
MAX_CELLS = 400
SHAPES = ((1.0, 1.0), (1.0, 0.67), (0.67, 1.0), (0.67, 0.5), (0.5, 0.5))     # parts du côté de référence (lignes, colonnes)


def inside_poly(poly, x, z):
    """Points (x, z) dans le polygone (règle pair-impair) ; x et z scalaires ou tableaux."""
    x, z = np.asarray(x, float), np.asarray(z, float)
    hit = np.zeros(np.broadcast(x, z).shape, bool)
    for (xa, za), (xb, zb) in zip(poly, list(poly[1:]) + [poly[0]]):
        if za == zb:
            continue
        hit ^= ((za > z) != (zb > z)) & (x < (xb - xa) * (z - za) / (zb - za) + xa)
    return hit


def longest_edge_angle(poly) -> float:
    best, ang = -1.0, 0.0
    for (xa, za), (xb, zb) in zip(poly, list(poly[1:]) + [poly[0]]):
        d = math.hypot(xb - xa, zb - za)
        if d > best + 1e-6:
            best, ang = d, math.atan2(zb - za, xb - xa)
    return ang


def grid_cells(poly, step: float, angle: float) -> list[tuple[float, float, int, int]]:
    """Mailles (x, z, ligne, colonne) dont le centre est dans le polygone ; lignes parallèles à `angle`.
    Même découpage que l'aperçu de la carte 2D (gridCells, map.js)."""
    ca, sa = math.cos(angle), math.sin(angle)
    us = [x * ca + z * sa for x, z in poly]
    vs = [-x * sa + z * ca for x, z in poly]
    nu = max(1, int(math.ceil((max(us) - min(us)) / step - 1e-6)))
    nv = max(1, int(math.ceil((max(vs) - min(vs)) / step - 1e-6)))
    u0 = (max(us) + min(us)) / 2 - nu * step / 2
    v0 = (max(vs) + min(vs)) / 2 - nv * step / 2
    uu, vv = np.meshgrid(u0 + (np.arange(nu) + 0.5) * step, v0 + (np.arange(nv) + 0.5) * step)
    xx, zz = uu * ca - vv * sa, uu * sa + vv * ca
    hit = inside_poly(poly, xx, zz)
    out = [(float(xx[r, c]), float(zz[r, c]), int(r), int(c)) for r, c in np.argwhere(hit)]
    if not out:                                       # zone plus petite qu'une maille
        out = [(sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly), 0, 0)]
    return out


def path_length(pts) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def sweep(cells, start) -> list[tuple[float, float]]:
    """Trajectoire en lignes aller-retour sur les mailles données : extrémités des lignes, dans le sens (parmi
    quatre) qui raccourcit le plus le trajet depuis `start`."""
    rows: dict[int, list] = {}
    for c in cells:
        rows.setdefault(c[2], []).append(c)
    best, best_l = [], math.inf
    for desc in (False, True):
        for flip in (False, True):
            pts, rev = [], flip
            for r in sorted(rows, reverse=desc):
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
            length = path_length([start] + pts)
            if length < best_l:
                best, best_l = pts, length
    return best


class Zone:
    def __init__(self, zid: str, drone: str, kind: str, mission: str, poly, step: float, angle: float, t: float):
        self.id, self.drone, self.kind, self.mission = zid, drone, kind, mission
        self.poly = [(float(x), float(z)) for x, z in poly]
        self.step, self.angle, self.t = step, angle, t
        self.cells = grid_cells(self.poly, step, angle)
        self.xy = np.array([c[:2] for c in self.cells])
        self.done = np.zeros(len(self.cells), bool)
        self.points: list[tuple[float, float]] = []
        self.passes = 0
        self.retry = 0
        self.status = "en cours"                      # en cours, suspendue, terminee, annulee
        self.phase = "balayage"                       # intervention : balayage, attaque, observation
        self.incident = None
        self.since = t                                # début du passage en cours, ou de la suspension
        self.adjusted: list[str] = []                 # drones pour lesquels la zone a été ajustée

    @property
    def active(self) -> bool:
        return self.status not in CLOSED

    def remaining(self) -> list:
        return [c for c, d in zip(self.cells, self.done) if not d]

    def give_up(self, other: "Zone") -> int:
        """Retire les mailles situées dans une autre zone ; nombre de mailles laissées."""
        if not len(self.xy):
            return 0
        mask = np.asarray(inside_poly(other.poly, self.xy[:, 0], self.xy[:, 1]), bool)
        n = int(mask.sum())
        if n:
            self.cells = [c for c, m in zip(self.cells, mask) if not m]
            self.xy = self.xy[~mask]
            self.done = self.done[~mask]
        return n


class Raster:
    """Maillage de toute la carte au pas d'un rôle : risque par maille et dernier passage."""

    def __init__(self, world, step: float):
        self.step = step
        b = step / world.cell
        self.nx, self.nz = int((world.x1 - world.x0) // step), int((world.z1 - world.z0) // step)
        # somme du risque par maille (image intégrale : le pas n'est pas forcément multiple de 30 m)
        cum = np.pad(world.risk.astype(np.float64).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        ri = np.round(np.arange(self.nz + 1) * b).astype(int).clip(0, world.rows)
        ci = np.round(np.arange(self.nx + 1) * b).astype(int).clip(0, world.cols)
        s = cum[np.ix_(ri, ci)]
        self.risk = s[1:, 1:] - s[:-1, 1:] - s[1:, :-1] + s[:-1, :-1]
        self.x = world.x0 + (np.arange(self.nx) + 0.5) * step
        self.z = world.z0 + (np.arange(self.nz) + 0.5) * step
        self.X, self.Z = np.meshgrid(self.x, self.z)
        self.seen = np.full((self.nz, self.nx), -np.inf)

    def visit(self, x: float, z: float, t: float) -> None:
        r, c = int((z - self.z[0]) / self.step + 0.5), int((x - self.x[0]) / self.step + 0.5)
        if 0 <= r < self.nz and 0 <= c < self.nx:
            self.seen[r, c] = t

    def rect(self, r: int, c: int, nr: int, nc: int) -> list[tuple[float, float]]:
        h = self.step / 2
        x0, z0 = float(self.x[c]) - h, float(self.z[r]) - h
        x1, z1 = x0 + nc * self.step, z0 + nr * self.step
        return [(x0, z0), (x1, z0), (x1, z1), (x0, z1)]

    @staticmethod
    def window(a, nr: int, nc: int):
        """Somme glissante sur nr lignes et nc colonnes."""
        cum = np.pad(a.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return cum[nr:, nc:] - cum[:-nr, nc:] - cum[nr:, :-nc] + cum[:-nr, :-nc]


class Patrols:
    def __init__(self, fleet, cfg: dict):
        self.fleet, self.sim, self.world = fleet, fleet.sim, fleet.world
        q = cfg or {}
        self.on = fleet.fcfg.get("patrouille", "quadrillage") == "quadrillage"
        self.step_wing = float(q.get("maille_aile_m", 500))
        self.n_wing = int(q.get("cote_aile", 6))
        self.step_multi = float(q.get("maille_multirotor_m", 120))
        self.step_drop = float(q.get("maille_largueur_m", 60))   # caméra verticale : bande étroite
        self.n_multi = int(q.get("cote_multirotor", 5))
        self.revisit_s = float(q.get("revisite_s", 3600))
        self.spread_m = float(q.get("ecart_m", 4000))         # on s'éloigne des zones déjà surveillées
        self.keep_s = float(q.get("reprise_s", 1500))         # zone interrompue : reprise possible pendant ce délai
        self.rmax = float(fleet.fcfg.get("patrouille_rayon_km", 11.0)) * 1000
        self.zones: list[Zone] = []
        self.rasters: dict[float, Raster] = {}
        self._acc = 0.0
        self._n = 0
        self.stats = {"zones": 0, "verifiees": 0, "ajustements": 0, "mailles": 0}

    # ------------------------------------------------------------- accès
    def held(self, d) -> Zone | None:
        """Zone du drone, même interrompue."""
        return next((z for z in reversed(self.zones) if z.drone == d.id and z.active), None)

    def _new_id(self) -> str:
        self._n += 1
        return f"Z{self._n}"

    def raster(self, step: float) -> Raster:
        if step not in self.rasters:
            self.rasters[step] = Raster(self.world, step)
        return self.rasters[step]

    def _others(self, d) -> list[Zone]:
        """Zones des autres drones à ne pas gêner (une zone automatique interrompue ne réserve plus rien)."""
        return [z for z in self.zones if z.active and z.drone != d.id and (z.kind == "manuel" or z.status == "en cours")]

    def step_of(self, d) -> float:
        return self.step_wing if d.m.fixed_wing else self.step_drop if d.m.role == "largueur" else self.step_multi

    @staticmethod
    def _speed(d) -> float:
        return max(5.0, d.m.v_cruise)

    def _reachable(self, d, cells) -> bool:
        x, z = min((c[:2] for c in cells), key=lambda p: math.hypot(p[0] - d.x, p[1] - d.z))
        return self.fleet.can_reach(d, x, z, 60.0)

    # ------------------------------------------------------------- zone automatique
    def patrol_task(self, d) -> dict | None:
        """Tâche de patrouille : reprise de la zone interrompue, sinon nouvelle zone. None : batterie trop basse."""
        t = self.sim.t
        z = self.held(d)
        if z is not None and z.mission == "intervention":     # ordre de patrouille : l'intervention est close
            z.status, z.since = "annulee", t
            z = None
        if z is not None:
            if z.kind == "auto":
                self._yield_to_others(z, d)
            if z.remaining() and self._reachable(d, z.remaining()) and \
                    (z.kind == "manuel" or z.status == "en cours" or t - z.since < self.keep_s):
                return self._task(d, z, t)
            z.status, z.since = "terminee", t
        z = self._choose(d, t)
        return self._task(d, z, t) if z is not None else None

    def _task(self, d, z: Zone, t: float) -> dict:
        z.status, z.phase, z.since = "en cours", "balayage", t
        z.points = sweep(z.remaining(), (d.x, d.z))
        return {"type": "patrol", "points": list(z.points), "zone": z.id, "agl": d.m.mission_agl}

    def _choose(self, d, t: float) -> Zone | None:
        """Nouvelle zone automatique, qui n'empiète sur celle d'aucun autre drone. None si aucune n'est à portée."""
        wing = d.m.fixed_wing
        step, n = self.step_of(d), self.n_wing if wing else self.n_multi
        ra = self.raster(step)
        X, Z, w = ra.X, ra.Z, self.world
        hx, hz = d.home
        rad = self.rmax if wing else min(self.rmax, 600.0 * self.fleet.range_km(d.m.role, 120.0))
        m = 700.0 if wing else 100.0
        ok = (np.hypot(X - hx, Z - hz) <= max(rad, (n + 1) * step)) & (X > w.x0 + m) & (X < w.x1 - m) & (Z > w.z0 + m) & (Z < w.z1 - m)
        # plancher : une zone sans forêt reste préférable à ne pas patrouiller
        val = (ra.risk + 1e-9) * np.clip((t - ra.seen) / self.revisit_s, 0.0, 1.0)
        taken = np.zeros(val.shape, bool)
        near = np.zeros(val.shape, bool)
        others = self._others(d)
        for o in others:
            taken |= inside_poly(o.poly, X, Z)
            cx, cz = np.mean(o.poly, axis=0)
            near |= np.hypot(X - cx, Z - cz) < (self.spread_m if wing else 300.0)
        val = np.where(near, 0.3 * val, val)
        v = self._speed(d)
        cands, wished = [], None                               # wished : meilleur rectangle sans tenir compte des autres
        for fr, fc in SHAPES:
            nr, nc = max(2, round(n * fr)), max(2, round(n * fc))
            full = Raster.window(ok.astype(float), nr, nc) > nr * nc - 0.5
            free = Raster.window(taken.astype(float), nr, nc) < 0.5
            zx = ra.x[:full.shape[1]] + (nc - 1) * step / 2
            zz = ra.z[:full.shape[0]] + (nr - 1) * step / 2
            ZX, ZZ = np.meshgrid(zx, zz)
            length = (min(nr, nc) * max(nr, nc) - 1) * step
            rate = Raster.window(val, nr, nc) / ((np.hypot(ZX - d.x, ZZ - d.z) + length) / v)
            rate *= (nr * nc) ** 0.35                          # à rendement égal, une grande zone plutôt que plusieurs petites
            rate = np.where(full, rate, -1.0)
            i = int(np.argmax(rate))
            if rate.flat[i] > 0 and (wished is None or rate.flat[i] > wished[0]):
                r, c = np.unravel_index(i, rate.shape)
                wished = (float(rate.flat[i]), bool(free.flat[i]), ra.rect(int(r), int(c), nr, nc))
            rate = np.where(free, rate, -1.0)
            for i in np.argsort(-rate, axis=None)[:25]:
                if rate.flat[i] <= 0:
                    break
                r, c = np.unravel_index(i, rate.shape)
                cands.append((float(rate.flat[i]), int(r), int(c), nr, nc, length, float(ZX.flat[i]), float(ZZ.flat[i])))
        cands.sort(key=lambda k: -k[0])
        for _, r, c, nr, nc, length, cx, cz in cands:
            if not self.fleet.can_reach(d, cx, cz, length / v):
                continue
            z = Zone(self._new_id(), d.id, "auto", "patrouille", ra.rect(r, c, nr, nc), step, 0.0 if nc >= nr else math.pi / 2, t)
            self.zones.append(z)
            self.stats["zones"] += 1
            if wished is not None and not wished[1]:
                z.adjusted = sorted({o.drone for o in others if inside_poly(wished[2], o.xy[:, 0], o.xy[:, 1]).any()})
                self.stats["ajustements"] += 1
            return z
        return None

    def _yield_to_others(self, z: Zone, d) -> int:
        """La zone z laisse aux autres drones les mailles qu'ils surveillent déjà."""
        n = 0
        for o in self._others(d):
            k = z.give_up(o)
            if k:
                n += k
                z.adjusted = sorted(set(z.adjusted) | {o.drone})
                self.stats["ajustements"] += 1
                self._say(d, f"zone {z.id} ajustée : {k} maille(s) laissée(s) à {o.drone} ({o.id}).")
        return n

    # ------------------------------------------------------------- zone de l'opérateur
    def operator_zone(self, a: dict, t: float) -> str:
        poly = [tuple(p) for p in a["polygon"]]
        mission = a.get("mission", "patrouille")
        want = a.get("drone", "auto")
        area = abs(sum(xa * zb - xb * za for (xa, za), (xb, zb) in zip(poly, poly[1:] + poly[:1]))) / 2
        cx, cz = sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)
        if want == "auto":
            d, why = self._pick(mission, area, cx, cz)
        else:
            d, why = self.fleet.by_id.get(want), "drone inconnu"
        if d is None:
            return self._refuse("PC", f"Zone quadrillée refusée : {why}")
        if d.state == "TRANSPORT" or getattr(d, "external", None) is not None:
            return self._refuse(d.id, f"Zone quadrillée refusée : {d.id} est transporté ou piloté par un autopilote réel")
        if d.state == "RETURN_BASE" and d.failsafe:
            return self._refuse(d.id, f"Zone quadrillée refusée : {d.id} rentre ({d.failsafe})")
        if mission == "intervention" and d.m.payload and d.payload <= 0:
            return self._refuse(d.id, f"Zone quadrillée refusée : {d.id} n'a plus de boules à larguer")
        step = float(a.get("step") or self.default_step(d, area))
        z = Zone("", d.id, "manuel", mission, poly, step, longest_edge_angle(poly), t)
        if len(z.cells) > MAX_CELLS:
            return self._refuse(d.id, f"Zone quadrillée refusée : {len(z.cells)} mailles de {step:.0f} m (maximum {MAX_CELLS}), "
                                      f"élargir la maille ou réduire la zone")
        if not all(self.fleet.can_reach(d, x, zz, 30.0) for x, zz in poly):
            return self._refuse(d.id, f"Zone quadrillée refusée : hors de portée de {d.id} (retour compris, vent actuel)")
        if mission == "patrouille":                            # une autre zone dessinée garde ses mailles
            for o in self._others(d):
                if o.kind == "manuel" and o.mission == "patrouille" and z.give_up(o):
                    z.adjusted = sorted(set(z.adjusted) | {o.drone})
                    self.stats["ajustements"] += 1
            if not z.cells:
                return self._refuse(d.id, f"Zone quadrillée refusée : déjà surveillée par {', '.join(z.adjusted)}")
        self.cancel(d, t)
        z.id = self._new_id()
        self.zones.append(z)
        self.stats["zones"] += 1
        self._assign(d, z, t)
        # patrouilles automatiques sous la zone : elles laissent les mailles communes
        for o in [o for o in self.zones if o.kind == "auto" and o.status == "en cours" and o.drone != d.id]:
            od = self.fleet.by_id[o.drone]
            if self._yield_to_others(o, od):
                self._replan(od, o, t)
        mins = path_length([(d.x, d.z)] + z.points) / self._speed(d) / 60
        adj = f", ajustée pour ne pas empiéter sur {', '.join(z.adjusted)}" if z.adjusted else ""
        self.sim.emit("zone_assigned", {"zone": z.id, "drone": d.id, "role": d.m.role, "mission": mission, "cells": len(z.cells),
                                        "position": [round(cx, 1), round(self.world.height_at(cx, cz), 1), round(cz, 1)]})
        self._say(d, f"{z.id} : {mission} sur {area / 1e4:.0f} ha, {len(z.cells)} mailles de {step:.0f} m, environ {max(1, mins):.0f} min{adj}.")
        return f"Ordre de l'opérateur : {d.id} → {mission} dans la zone {z.id} ({len(z.cells)} mailles)"

    def default_step(self, d, area: float) -> float:
        return max(min(self.step_of(d), max(40.0, math.sqrt(area) / 3.0)), math.sqrt(area / 320.0))

    def _pick(self, mission: str, area: float, cx: float, cz: float):
        """Drone le plus proche capable de la mission : posé et prêt, ou en patrouille automatique."""
        if mission == "intervention":
            roles = ("largueur", "eclaireur")
        else:
            roles = ("sentinelle", "eclaireur") if area > 6e5 else ("eclaireur", "sentinelle")
        for role in roles:
            c = [d for d in self.fleet.drones if d.m.role == role and not d.manual and not d.failsafe and d.state in ("IDLE", "PATROL")
                 and (not d.m.payload or d.payload > 0) and self.fleet.can_reach(d, cx, cz, 60.0)]
            if c:
                return min(c, key=lambda d: math.hypot(d.x - cx, d.z - cz)), ""
        return None, "aucun drone libre à portée pour cette mission"

    def _refuse(self, frm: str, text: str) -> str:
        self.sim.radio(frm, "PC" if frm != "PC" else "opérateur", "drones", text + ".", "haute")
        return text

    def _say(self, d, text: str) -> None:
        if d.connected:
            self.sim.radio(d.id, "PC", "drones", text)

    def _assign(self, d, z: Zone, t: float) -> None:
        if z.kind == "manuel":
            d.manual = True
        d.assign(self._task(d, z, t), t)

    def _replan(self, d, z: Zone, t: float) -> None:
        """Nouvelle trajectoire sur les mailles restantes, sans changement de tâche."""
        if not z.remaining():
            self._complete(d, z, t)
        elif (d.task or {}).get("zone") == z.id:
            z.points = sweep(z.remaining(), (d.x, d.z))
            d.task["points"] = list(z.points)
            d.wp = 0

    def cancel(self, d, t: float) -> None:
        """L'opérateur donne un autre ordre au drone : sa zone est abandonnée."""
        z = self.held(d)
        if z is not None:
            z.status, z.since = "annulee", t

    def cancel_zone(self, zid: str, t: float) -> str:
        z = next((z for z in self.zones if z.id == zid and z.active), None)
        if z is None:
            return f"Zone {zid} : rien à annuler"
        d = self.fleet.by_id[z.drone]
        mine = (d.task or {}).get("zone") == z.id or z.kind == "manuel"
        z.status, z.since = "annulee", t
        if mine:
            d.manual = False
            if d.flying:
                self.fleet.release_drone(d, t)
        return f"Zone {zid} annulée : {d.id} rendu à l'orchestrateur"

    # ------------------------------------------------------------- évolution
    def step(self, dt: float, t: float) -> None:
        self._acc += dt
        if self._acc < 1.0:
            return
        self._acc = 0.0
        for d in self.fleet.drones:
            if d.state == "PATROL":
                for ra in self.rasters.values():
                    ra.visit(d.x, d.z, t)
        for z in [z for z in self.zones if z.active]:
            d = self.fleet.by_id[z.drone]
            if (d.task or {}).get("zone") == z.id:
                if d.state == "PATROL":
                    self._progress(d, z, t)
            elif z.status == "en cours" and z.phase == "balayage":
                z.status, z.since = "suspendue", t              # dérouté, en retour, en charge...
            if z.active and z.kind == "manuel":
                self._manual(d, z, t)
            elif z.active and z.status == "suspendue" and t - z.since > self.keep_s:
                z.status, z.since = "terminee", t
        if len(self.zones) > 60:
            self.zones = [z for z in self.zones if z.active]

    def _progress(self, d, z: Zone, t: float) -> None:
        near = np.hypot(z.xy[:, 0] - d.x, z.xy[:, 1] - d.z) <= 0.62 * z.step
        self.stats["mailles"] += int((near & ~z.done).sum())
        z.done |= near
        if z.mission == "intervention" and self._engage_fire(d, z, t):
            return
        if z.done.all():
            self._complete(d, z, t)
        elif d.wp >= len(d.task["points"]):                     # mailles manquées (virage, rafale) : second passage
            z.retry += 1
            if z.retry > 2:
                z.done[:] = True
                self._complete(d, z, t)
            else:
                self._replan(d, z, t)

    def _complete(self, d, z: Zone, t: float) -> None:
        mins = (t - z.since) / 60
        z.passes += 1
        z.retry = 0
        self.stats["verifiees"] += 1
        self.sim.emit("zone_completed", {"zone": z.id, "drone": d.id, "role": d.m.role, "mission": z.mission, "cells": len(z.cells),
                                         "passes": z.passes, "duration_min": round(mins, 1),
                                         "position": [round(d.x, 1), round(d.y, 1), round(d.z, 1)]})
        if z.kind == "manuel" and z.mission == "patrouille":
            z.done[:] = False                                   # boucle jusqu'à ce que l'opérateur rende la main
            if self._reachable(d, z.cells):
                self._assign(d, z, t)
            else:
                d.assign({"type": "return"}, t)                 # reprise après l'échange de batterie (_manual)
            return
        z.status, z.since = "terminee", t
        if z.kind == "manuel":
            self._say(d, f"{z.id} entièrement vérifiée : fin d'intervention.")
            d.manual = False
            self.fleet.release_drone(d, t)
            return
        new = self._choose(d, t)
        if new is None:
            self._say(d, f"{z.id} entièrement vérifiée ; batterie {d.battery_pct:.0f} %, retour avant une nouvelle zone.")
            d.assign({"type": "return"}, t)
            return
        d.assign(self._task(d, new, t), t)
        adj = f", ajustée pour ne pas empiéter sur {', '.join(new.adjusted)}" if new.adjusted else ""
        self._say(d, f"{z.id} entièrement vérifiée ({len(z.cells)} mailles en {mins:.0f} min) ; nouvelle zone {new.id}{adj}.")

    # ------------------------------------------------------------- zones de l'opérateur : reprise, intervention
    def _manual(self, d, z: Zone, t: float) -> None:
        if z.phase != "balayage":
            inc = self.fleet.incident(z.incident)
            task = d.task or {}
            busy = d.flying and task.get("incident") == z.incident and task.get("type") in ("drop", "observe")
            over = inc is None or inc["status"] in ("eteint", "leve", "fusionne")
            if busy and not (over and z.phase == "observation"):
                return
            if d.flying and d.state not in ("STARTING", "LANDING") and not d.failsafe and (not d.m.payload or d.payload > 0):
                z.phase = "balayage"                             # feu traité : le balayage reprend
                if not z.remaining():
                    self._complete(d, z, t)
                elif self._reachable(d, z.remaining()):
                    self._assign(d, z, t)
                else:
                    z.status, z.since = "suspendue", t           # batterie trop basse : reprise après l'échange
                    if d.state != "RETURN_BASE":
                        d.assign({"type": "return"}, t)
                return
            z.phase, z.status, z.since = "balayage", "suspendue", t
        if z.status != "suspendue" or d.state != "IDLE" or (d.task or {}).get("type") not in (None, "return"):
            return
        if d.m.payload and d.payload <= 0 and z.mission == "intervention":   # poste automatique : pas de rechargement
            z.status, z.since = "terminee", t
            d.manual = False
            return
        w = self.sim.weather                                     # batterie échangée : reprise aux mailles restantes
        if not z.remaining():
            z.done[:] = False
        if w.wind_speed <= d.m.wind_max and w.gust_now <= 1.5 * d.m.wind_max and self._reachable(d, z.remaining()):
            self._say(d, f"batterie échangée, reprise de {z.id} ({int(z.done.sum())}/{len(z.cells)} mailles vérifiées).")
            self._assign(d, z, t)

    def _engage_fire(self, d, z: Zone, t: float) -> bool:
        """Intervention : feu connu dans la zone, le drone le traite."""
        if d.m.payload and d.payload <= 0:
            return False
        w = self.world
        xs, zs = [p[0] for p in z.poly], [p[1] for p in z.poly]
        r0, c0 = w.rc(min(xs), min(zs))
        r1, c1 = w.rc(max(xs), max(zs))
        r0, c0 = max(r0, 0), max(c0, 0)
        rc = np.argwhere(self.fleet.known[r0:r1 + 1, c0:c1 + 1] == BURNING)
        x = w.x0 + (rc[:, 1] + c0 + 0.5) * w.cell
        zz = w.z0 + (rc[:, 0] + r0 + 0.5) * w.cell
        hit = inside_poly(z.poly, x, zz)
        if not hit.any():
            return False
        x, zz = x[hit], zz[hit]
        i = int(np.argmin(np.hypot(x - d.x, zz - d.z)))
        fx, fz = float(x[i]), float(zz[i])
        inc = self.fleet._find(fx, fz, 1500) or self.fleet.operator_incident(d, fx, fz, t)
        z.incident = inc["id"]
        if d.m.payload:
            z.phase = "attaque"
            d.assign(self.fleet.drop_task(inc, d, (fx, fz)), t)
            self._say(d, f"{z.id} : feu dans la zone ({inc['id']}), attaque ({d.payload} boule(s)).")
        else:
            z.phase = "observation"
            d.assign(self.fleet.observe_task(inc, d), t)
            self._say(d, f"{z.id} : feu dans la zone ({inc['id']}), observation.")
        return True

    # ------------------------------------------------------------- télémétrie
    def state(self) -> list[dict]:
        out = []
        for z in self.zones:
            if not z.active:
                continue
            d = self.fleet.by_id[z.drone]
            on = (d.task or {}).get("zone") == z.id
            out.append({"id": z.id, "drone": z.drone, "kind": z.kind, "mission": z.mission, "status": z.status, "phase": z.phase,
                        "poly": [[round(x), round(zz)] for x, zz in z.poly], "step": round(z.step, 1), "angle": round(z.angle, 4),
                        "cells": [[round(c[0]), round(c[1])] for c in z.cells], "done": "".join("1" if k else "0" for k in z.done),
                        "path": [[round(x), round(zz)] for x, zz in z.points], "wp": min(d.wp, len(z.points)) if on else 0,
                        "passes": z.passes, "adjusted": z.adjusted})
        for d in self.fleet.drones:                               # circuits en boucle (règles, anciens plans)
            task = d.task or {}
            if task.get("type") == "patrol" and not task.get("zone") and d.flying:
                pts = task["points"]
                out.append({"id": f"C-{d.id}", "drone": d.id, "kind": "boucle", "mission": "patrouille", "status": "en cours",
                            "phase": "balayage", "poly": [], "step": 0, "angle": 0, "cells": [], "done": "",
                            "path": [[round(p[0]), round(p[1])] for p in [*pts, pts[0]]], "wp": d.wp % len(pts),
                            "passes": d.wp // len(pts), "adjusted": []})
        return out
