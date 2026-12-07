"""Propagation du feu : automate cellulaire probabiliste sur la grille du paquet monde (30 m).

Pour chaque cellule en feu et chacune de ses 8 voisines combustibles, le taux d'inflammation est
    taux = VPF(combustible de la cible) × f_vent × f_pente × f_humidité [× f_cimes] / distance
avec
    VPF        vitesse de propagation de référence (sol plat, sans vent), en m/min, par combustible
    f_vent     = exp(c_v · U · cos θ)     θ : angle entre le vent et la direction de propagation
    f_pente    = exp(c_p · α)             α : pente vers la cible en degrés (positive en montée)
    f_humidité = 1 - (teneur en eau / teneur d'extinction)^1.5
    f_cimes    feu de cimes en forêt dense par vent fort
(forme de l'automate d'Alexandridis et al., 2008 ; coefficients c_v et c_p repris de cet article).
La probabilité sur un pas dt est 1 - exp(-taux · dt). Les cellules brûlent pendant une durée
propre à chaque combustible, puis deviennent « brûlées ». Par vent fort, des brandons peuvent
allumer des foyers secondaires sous le vent (sautes de feu).

États (identiques à Godot et au poste de commandement) : 0 non combustible, 1 combustible,
2 en feu, 3 brûlé.
"""
from __future__ import annotations

import math

import numpy as np

EMPTY, FUEL, BURNING, BURNT = 0, 1, 2, 3
OFFSETS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]   # (dligne, dcolonne)


def _shift(a: np.ndarray, dr: int, dc: int, fill=0) -> np.ndarray:
    """out[r, c] = a[r - dr, c - dc] (valeur de la cellule source pour la cible (r, c))."""
    out = np.full_like(a, fill)
    h, w = a.shape
    out[max(dr, 0):h + min(dr, 0), max(dc, 0):w + min(dc, 0)] = a[max(-dr, 0):h - max(dr, 0), max(-dc, 0):w - max(dc, 0)]
    return out


class Fire:
    def __init__(self, world, cfg: dict, rng: np.random.Generator):
        self.world = world
        self.rng = rng
        self.cell = world.cell
        self.dem = world.dem
        self.fuel = world.fuel
        self.state = np.where(world.fuel > 0, FUEL, EMPTY).astype(np.uint8)
        self.base = self.state.copy()
        self.burn_left = np.zeros(self.state.shape, np.float32)
        self.ignite_t = np.full(self.state.shape, -1.0, np.float32)   # instant d'inflammation (âge du foyer)
        self.burnt_t = np.full(self.state.shape, -1.0, np.float32)    # fin de combustion (âge des braises)
        self.wet_until = np.zeros(self.state.shape, np.float32)       # mouillé par les lances : ininflammable
        self.t = 0.0

        n = int(self.fuel.max()) + 1
        self.ros = np.zeros(max(n, 6), np.float32)       # m/s par combustible
        self.burn_s = np.zeros(max(n, 6), np.float32)
        for k, v in (cfg.get("ros_m_min") or {}).items():
            self.ros[int(k)] = float(v) / 60.0
        for k, v in (cfg.get("burn_min") or {}).items():
            self.burn_s[int(k)] = float(v) * 60.0
        self.tick = float(cfg.get("tick", 2.0))
        self.acceleration = float(cfg.get("acceleration", 1.0))
        self.c_wind = float(cfg.get("wind_coef", 0.1783))
        self.c_slope = float(cfg.get("slope_coef", 0.078))
        self.m_ext = float(cfg.get("moisture_extinction", 30.0))
        self.crown_wind = float(cfg.get("crown_wind_ms", 8.0))
        self.crown_factor = float(cfg.get("crown_factor", 2.5))
        self.spot = cfg.get("spotting") or {}
        self._acc = 0.0
        self.burning_count = 0
        self.burnt_count = 0
        self.ignitions: list[dict] = []        # foyers allumés (pour les événements et le bilan)

    # ------------------------------------------------------------- allumage
    def ignite_cell(self, r: int, c: int, search: int = 6) -> tuple[int, int] | None:
        """Allume la cellule (r, c), ou la plus proche cellule combustible dans un rayon de `search`."""
        best = None
        for rad in range(search + 1):
            for dr in range(-rad, rad + 1):
                for dc in range(-rad, rad + 1):
                    if max(abs(dr), abs(dc)) != rad:
                        continue
                    rr, cc = r + dr, c + dc
                    if self.world.inside(rr, cc) and self.state[rr, cc] == FUEL:
                        best = (rr, cc)
                        break
                if best:
                    break
            if best:
                break
        if best is None:
            return None
        rr, cc = best
        self.state[rr, cc] = BURNING
        self.burn_left[rr, cc] = self.burn_s[self.fuel[rr, cc]]
        self.ignite_t[rr, cc] = self.t
        self.burning_count += 1
        return best

    def small_patches(self, max_ha: float) -> np.ndarray:
        """1 sur les cellules de forêt des bosquets de moins de max_ha (trouées d'une cellule comblées, comme
        sim/coverage.py), 0 ailleurs."""
        import cv2
        forest = (self.fuel >= 4).astype(np.uint8)
        closed = cv2.morphologyEx(forest, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, blob = cv2.connectedComponents(closed, connectivity=8)
        lab = np.where(forest > 0, blob, 0)
        counts = np.bincount(lab.ravel(), minlength=n)
        small = counts * self.cell * self.cell / 1e4 < max_ha
        small[0] = False
        return small[lab].astype(np.float64)

    def random_forest_cell(self, max_dist_m: float, weights: np.ndarray | None = None) -> tuple[int, int] | None:
        """Cellule de forêt (claire ou dense) tirée au hasard à moins de max_dist_m de l'origine ;
        uniformément, ou selon `weights` (carte du risque de départ de feu)."""
        r0, c0 = self.world.rc(0.0, 0.0)
        rad = int(max_dist_m / self.cell)
        win = (slice(max(r0 - rad, 0), r0 + rad), slice(max(c0 - rad, 0), c0 + rad))
        rr, cc = np.nonzero((self.fuel[win] >= 4) & (self.state[win] == FUEL))
        if not len(rr):
            return None
        if weights is None:
            i = int(self.rng.integers(len(rr)))
        else:
            p = weights[win][rr, cc].astype(np.float64)
            i = int(self.rng.choice(len(rr), p=p / p.sum())) if p.sum() > 0 else int(self.rng.integers(len(rr)))
        return int(rr[i]) + win[0].start, int(cc[i]) + win[1].start

    # ------------------------------------------------------------- évolution
    def step(self, dts: float, weather, speed: float = 1.0) -> list[tuple[int, int]]:
        """Avance de dts secondes simulées ; le pas du feu s'allonge en accéléré (calcul borné)."""
        self._acc += dts
        self.t += dts
        tick = min(15.0, max(self.tick, 0.5 * speed))
        spots: list[tuple[int, int]] = []
        while self._acc >= tick:
            self._acc -= tick
            spots += self._tick(tick * self.acceleration, weather)
        return spots

    def _tick(self, dt: float, weather) -> list[tuple[int, int]]:
        if self.burning_count == 0:
            return []
        rows, cols = np.nonzero(self.state == BURNING)
        if not len(rows):
            self.burning_count = 0
            return []
        H, W = self.state.shape
        r0, r1 = max(int(rows.min()) - 1, 0), min(int(rows.max()) + 2, H)
        c0, c1 = max(int(cols.min()) - 1, 0), min(int(cols.max()) + 2, W)
        S = self.state[r0:r1, c0:c1]                  # vues : modifiées sur place
        BL = self.burn_left[r0:r1, c0:c1]
        D = self.dem[r0:r1, c0:c1]
        F = self.fuel[r0:r1, c0:c1]
        B = (S == BURNING)

        U = weather.wind_speed
        wx, wz = weather.wind_vector()
        fm = weather.fuel_moisture()
        f_moist = max(0.0, 1.0 - (fm / self.m_ext) ** 1.5)
        ros = self.ros[F]
        if U >= self.crown_wind:
            ros = np.where(F == 5, ros * self.crown_factor, ros)
        base_rate = ros * f_moist

        survive = np.ones(S.shape, np.float32)
        if f_moist > 0:
            for dr, dc in OFFSETS:
                src = _shift(B, dr, dc, False)
                if not src.any():
                    continue
                dist = self.cell * math.hypot(dr, dc)
                cos_w = ((wx * dc + wz * dr) / (U * math.hypot(dr, dc))) if U > 1e-6 else 0.0
                f_wind = math.exp(self.c_wind * U * cos_w)
                slope = np.degrees(np.arctan((D - _shift(D, dr, dc, 0.0)) / dist))
                f_slope = np.exp(self.c_slope * np.clip(slope, -40, 40))
                rate = base_rate * f_wind * f_slope / dist
                p = 1.0 - np.exp(-rate * dt)
                survive *= np.where(src, 1.0 - p, 1.0).astype(np.float32)

        # fin de combustion, puis nouvelles inflammations
        BL[B] -= dt
        ended = B & (BL <= 0)
        S[ended] = BURNT
        self.burnt_t[r0:r1, c0:c1][ended] = self.t
        ign = (S == FUEL) & (self.rng.random(S.shape, dtype=np.float32) > survive) & (self.wet_until[r0:r1, c0:c1] <= self.t)
        n_ign = int(ign.sum())
        if n_ign:
            S[ign] = BURNING
            BL[ign] = self.burn_s[F[ign]] * self.rng.uniform(0.8, 1.2, n_ign).astype(np.float32)
            self.ignite_t[r0:r1, c0:c1][ign] = self.t
        self.burning_count += n_ign - int(ended.sum())
        self.burnt_count += int(ended.sum())

        spots = self._spotting(rows, cols, dt, weather, f_moist)
        return spots

    def _spotting(self, rows, cols, dt, weather, f_moist) -> list[tuple[int, int]]:
        U = weather.wind_speed
        if not self.spot or U < float(self.spot.get("min_wind_ms", 7.0)) or f_moist <= 0:
            return []
        src_fuel = self.fuel[rows, cols]
        cand = np.nonzero(src_fuel >= 3)[0]          # maquis et forêts : brandons
        if not len(cand):
            return []
        lam = len(cand) * float(self.spot.get("rate_per_min", 0.02)) * dt / 60.0 * (U / 10.0)
        n = int(self.rng.poisson(min(lam, 20.0)))
        dmin, dmax = self.spot.get("distance_m", [60, 400])
        out = []
        for _ in range(n):
            i = cand[int(self.rng.integers(len(cand)))]
            d = float(self.rng.uniform(dmin, dmax)) * U / 10.0
            a = math.radians(weather.wind_dir + float(self.rng.normal(0, 15)))
            r = int(rows[i] + round(math.sin(a) * d / self.cell))
            c = int(cols[i] + round(math.cos(a) * d / self.cell))
            if self.world.inside(r, c) and self.state[r, c] == FUEL and self.wet_until[r, c] <= self.t \
                    and self.rng.random() < f_moist:
                self.state[r, c] = BURNING
                self.burn_left[r, c] = self.burn_s[self.fuel[r, c]]
                self.ignite_t[r, c] = self.t
                self.burning_count += 1
                out.append((r, c))
        return out

    # ------------------------------------------------------------- extinction
    def suppress(self, r: int, c: int, efficiency: dict, rng) -> tuple[bool, float | None]:
        """Boule extinctrice sur la cellule (r, c). Efficace sur un foyer naissant : probabilité selon
        le combustible, divisée quand le foyer a plus de 2 min (feu développé). Retourne (éteint, âge)."""
        if not self.world.inside(r, c) or self.state[r, c] != BURNING:
            return False, None
        age = float(self.t - self.ignite_t[r, c])
        youth = 1.0 if age < 120 else max(0.25, 1.0 - (age - 120.0) / 600.0)
        p = float(efficiency.get(str(int(self.fuel[r, c])), 0.4)) * youth
        if rng.random() < p:
            self.state[r, c] = BURNT
            self.burnt_t[r, c] = self.t
            self.burn_left[r, c] = 0.0
            self.burning_count -= 1
            self.burnt_count += 1
            return True, age
        return False, age

    def extinguish(self, r: int, c: int, wet_s: float = 1200.0) -> bool:
        """Cellule éteinte à la lance ; elle et ses voisines restent mouillées wet_s secondes."""
        if not self.world.inside(r, c) or self.state[r, c] != BURNING:
            return False
        self.state[r, c] = BURNT
        self.burnt_t[r, c] = self.t
        self.burn_left[r, c] = 0.0
        self.burning_count -= 1
        self.burnt_count += 1
        self.wet(r, c, 1, wet_s)
        return True

    def wet(self, r: int, c: int, radius: int, seconds: float) -> None:
        r0, r1 = max(r - radius, 0), min(r + radius + 1, self.state.shape[0])
        c0, c1 = max(c - radius, 0), min(c + radius + 1, self.state.shape[1])
        self.wet_until[r0:r1, c0:c1] = np.maximum(self.wet_until[r0:r1, c0:c1], self.t + seconds)

    # ------------------------------------------------------------- bilan
    def stats(self) -> dict:
        ha = self.cell * self.cell / 10000.0
        return {"burning_cells": int(self.burning_count), "burnt_cells": int(self.burnt_count),
                "burnt_area_ha": round((self.burnt_count + self.burning_count) * ha, 2),
                "fire_active": self.burning_count > 0}
