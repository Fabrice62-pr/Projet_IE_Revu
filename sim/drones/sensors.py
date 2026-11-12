"""Capteurs embarqués simulés.

Caméra thermique (MLX90640, 32 × 24 pixels) : chaque pixel lance 2 × 2 rayons qui coupent le relief
(modèle numérique de surface : canopée comprise). La température vue est un mélange de radiances
(loi de Stefan-Boltzmann) du sol, de la végétation, de l'eau et du feu (fraction de flammes dans la
cellule de 30 m), atténuée par l'atmosphère, puis saturée à la plage du capteur (300 °C) et bruitée.
La détection d'un point chaud se fait SUR cette image (seuil au-dessus du fond), et la position est
obtenue en projetant le pixel le plus chaud sur le terrain (erreur GPS + erreur d'attitude).

Caméra visible : pas de rendu d'image (pas de moteur 3D) ; détection probabiliste du panache de
fumée selon la distance, la visibilité, le jour, la taille du feu et la ligne de vue au-dessus du relief.
Position estimée par relèvement (direction) et distance approchée : erreur ~15 % de la distance.
"""
from __future__ import annotations

import math

import numpy as np

from ..world.fire import BURNING, BURNT
from ..world.terrain import line_of_sight

SIGMA = 5.670e-8
T_FLAME, FLAME_FRACTION, T_SMOLDER, T_BURNT = 1100.0, 0.30, 520.0, 328.0   # K ; brûlé : cendres tièdes


def ground_temperature(world, fire_state, weather, r: np.ndarray, c: np.ndarray, xs=None, zs=None) -> np.ndarray:
    """Température de surface (K)⁴ aux points (xs, zs) des cellules (r, c), avant atténuation.
    Dans une cellule en feu, flammes et braises alternent selon une texture stable de maille 4 m."""
    t_air = weather.temperature + 273.15
    elev = weather.sun_elevation()
    sun = max(0.0, math.sin(math.radians(elev)))
    fuel = world.fuel[r, c]
    lc = world.landcover[r, c]
    open_ground = np.isin(fuel, (0, 1, 2))
    t = np.where(open_ground, t_air + 14.0 * sun - 3.0 * (sun == 0), t_air + 4.0 * sun - 1.0 * (sun == 0))
    t = np.where(fuel == 3, t_air + 9.0 * sun - 2.0 * (sun == 0), t)
    t = np.where(lc == 80, t_air - 3.0 + 2.0 * sun, t)                 # eau
    t = np.where(lc == 50, t_air + 12.0 * sun + 2.0, t)                # bâti (inertie)
    st = fire_state[r, c]
    t4 = t ** 4
    if xs is not None:
        n = np.sin(np.floor(xs / 4.0) * 12.9898 + np.floor(zs / 4.0) * 78.233) * 43758.5453
        flame = (n - np.floor(n)) < FLAME_FRACTION
        burning4 = np.where(flame, T_FLAME ** 4, T_SMOLDER ** 4)
    else:
        burning4 = FLAME_FRACTION * T_FLAME ** 4 + (1 - FLAME_FRACTION) * T_SMOLDER ** 4
    t4 = np.where(st == BURNING, burning4, t4)
    t4 = np.where(st == BURNT, T_BURNT ** 4, t4)
    return t4                                                          # on renvoie T⁴ (mélange en radiance)


class ThermalCamera:
    def __init__(self, spec: dict):
        self.model = spec.get("modele", "MLX90640")
        self.w, self.h = spec.get("resolution", [32, 24])
        self.fov_x, self.fov_y = (math.radians(a) for a in spec.get("champ_deg", [55, 35]))
        self.pitch = float(spec.get("inclinaison_deg", -45))
        self.t_max_c = float(spec.get("plage_c", [-40, 300])[1])
        self.noise = float(spec.get("bruit_k", 0.6))
        sub = 2
        u = (np.arange(self.w * sub) + 0.5) / (self.w * sub) - 0.5
        v = 0.5 - (np.arange(self.h * sub) + 0.5) / (self.h * sub)
        self._tx = np.tan(u * self.fov_x)[None, :]
        self._ty = np.tan(v * self.fov_y)[:, None]
        self.sub = sub

    def render(self, world, fire_state, weather, pos, yaw_deg: float, pitch_deg: float | None, rng):
        """Image (°C, h × w), points au sol des sous-rayons (x, z, valides) et distance médiane."""
        x0, y0, z0 = pos
        yaw, p = math.radians(yaw_deg), math.radians(self.pitch if pitch_deg is None else pitch_deg)
        f = np.array([math.cos(yaw) * math.cos(p), math.sin(p), math.sin(yaw) * math.cos(p)])
        right = np.array([-math.sin(yaw), 0.0, math.cos(yaw)])
        up = np.array([-math.cos(yaw) * math.sin(p), math.cos(p), -math.sin(yaw) * math.sin(p)])
        d = f[None, None, :] + self._tx[..., None] * right[None, None, :] + self._ty[..., None] * up[None, None, :]
        d /= np.linalg.norm(d, axis=-1, keepdims=True)
        t, hit = self._raymarch(world, x0, y0, z0, d)
        xs, zs = x0 + d[..., 0] * t, z0 + d[..., 2] * t
        inside = hit & (xs > world.x0) & (xs < world.x1) & (zs > world.z0) & (zs < world.z1)
        c = np.clip(((xs - world.x0) / world.cell).astype(int), 0, world.cols - 1)
        r = np.clip(((zs - world.z0) / world.cell).astype(int), 0, world.rows - 1)
        t_air4 = (weather.temperature + 273.15) ** 4
        t4 = ground_temperature(world, fire_state, weather, r, c, xs, zs)
        tau = np.exp(-t / 7000.0)
        t4 = np.where(inside, tau * t4 + (1 - tau) * t_air4, (weather.temperature + 253.15) ** 4)   # ciel : froid
        s = self.sub
        t4 = t4.reshape(self.h, s, self.w, s).mean(axis=(1, 3))
        img = t4 ** 0.25 - 273.15 + rng.normal(0.0, self.noise, (self.h, self.w))
        img = np.clip(img, -40.0, self.t_max_c)
        rng_med = float(np.median(t[inside])) if inside.any() else 0.0
        return img, (xs, zs, inside), rng_med

    STEP, MAX_RANGE = 30.0, 4500.0

    def _raymarch(self, world, x0, y0, z0, d):
        """Première intersection de chaque rayon avec le relief (pas de 30 m, puis interpolation)."""
        # portée utile : le rayon le plus rasant atteint le point le plus bas de la zone avant t_cap
        down = -d[..., 1]
        steep = down[down > 0.05]
        drop = y0 - float(world.dem_min)
        t_cap = self.MAX_RANGE if not steep.size else min(self.MAX_RANGE, drop / float(steep.min()) + self.STEP)
        ts = np.arange(0.0, t_cap + self.STEP, self.STEP, dtype=np.float32)
        dx, dy, dz = (d[..., k].astype(np.float32)[..., None] for k in range(3))
        xs, ys, zs = x0 + dx * ts, y0 + dy * ts, z0 + dz * ts
        c = np.clip(((xs - world.x0) / world.cell).astype(np.int32), 0, world.cols - 1)
        r = np.clip(((zs - world.z0) / world.cell).astype(np.int32), 0, world.rows - 1)
        above = ys - world.dem[r, c]                     # hauteur du rayon au-dessus du terrain
        below = above <= 0
        hit = below.any(axis=-1)
        i = np.argmax(below, axis=-1)
        i0 = np.maximum(i - 1, 0)
        h0 = np.take_along_axis(above, i0[..., None], -1)[..., 0]
        h1 = np.take_along_axis(above, i[..., None], -1)[..., 0]
        frac = np.where(h0 - h1 > 1e-6, h0 / np.maximum(h0 - h1, 1e-6), 0.0)
        t = ts[i0] + np.clip(frac, 0.0, 1.0) * self.STEP * (i > 0)
        hit &= down > 0.05
        return np.where(hit, t, self.MAX_RANGE), hit

    def detect(self, img, ground, pos, weather, rng, gps_err: float = 2.0):
        """Point chaud dans l'image : position estimée du pixel le plus chaud, ou None."""
        bg = float(np.median(img))
        thr = max(bg + 35.0, 90.0)
        hot = img > thr
        if not hot.any():
            return None
        j, i = np.unravel_index(int(np.argmax(img)), img.shape)
        s = self.sub
        xs, zs, ok = ground
        blk = (slice(j * s, j * s + s), slice(i * s, i * s + s))
        if not ok[blk].any():
            return None
        gx, gz = float(xs[blk][ok[blk]].mean()), float(zs[blk][ok[blk]].mean())
        dist = math.dist((pos[0], pos[2]), (gx, gz))
        err = gps_err + dist * math.radians(1.0)            # attitude ±1° (IMU du contrôleur de vol)
        gx += rng.normal(0, err)
        gz += rng.normal(0, err)
        conf = min(0.99, 0.6 + (float(img[j, i]) - thr) / 300.0 + 0.05 * int(hot.sum()))
        return {"x": gx, "z": gz, "temp_c": round(float(img[j, i]), 1), "pixels": int(hot.sum()),
                "distance_m": round(dist), "precision_m": round(err, 1), "confidence": round(conf, 2)}


class SmokeCamera:
    """Détection de panache de fumée par la caméra visible (modèle probabiliste)."""

    def __init__(self, spec: dict):
        self.model = spec.get("modele", "caméra")
        self.fov_x = math.radians(spec.get("champ_deg", [66, 41])[0])
        self.range_m = float(spec.get("portee_fumee_km", 8)) * 1000.0

    def detect(self, world, pos, yaw_deg: float, plumes: list[dict], weather, rng, dt: float):
        if weather.sun_elevation() < -3:
            return None                                     # nuit : la caméra visible ne voit pas la fumée
        vis = 1.0 if not weather.precip else (0.6 if weather.precip in ("bruine", "neige") else 0.3)
        best = None
        for pl in plumes:
            dx, dz = pl["x"] - pos[0], pl["z"] - pos[2]
            d = math.hypot(dx, dz)
            if d < 50 or d > self.range_m * vis:
                continue
            rel = (math.degrees(math.atan2(dz, dx)) - yaw_deg + 540) % 360 - 180
            if abs(math.radians(rel)) > self.fov_x / 2:
                continue
            top_y = pl["ground"] + pl["height"]
            if not line_of_sight(world, pos[0], pos[2], pos[1], pl["top_x"], pl["top_z"], top_y, step=world.cell * 3):
                continue
            p = 0.5 * (1.0 - d / (self.range_m * vis)) * min(1.0, pl["cells"] / 3.0)
            if rng.random() < 1.0 - math.exp(-p * dt / 2.0):
                if best is None or d < best[0]:
                    best = (d, pl, rel)
        if best is None:
            return None
        d, pl, rel = best
        bearing = math.degrees(math.atan2(pl["z"] - pos[2], pl["x"] - pos[0])) + rng.normal(0, 1.0)
        dist = d * (1.0 + rng.normal(0, 0.15))
        ex = pos[0] + math.cos(math.radians(bearing)) * dist
        ez = pos[2] + math.sin(math.radians(bearing)) * dist
        return {"x": ex, "z": ez, "bearing_deg": round(bearing % 360), "distance_m": round(dist),
                "precision_m": round(0.15 * d + 50), "confidence": round(min(0.9, 0.45 + pl["cells"] / 40.0), 2)}


def plumes_from_fire(world, fire, weather, tile_m: float = 600.0) -> list[dict]:
    """Panaches de fumée : un par groupe de cellules en feu (pavés de tile_m mètres)."""
    rc = np.argwhere(fire.state == BURNING)
    if not len(rc):
        return []
    k = max(1, int(tile_m / world.cell))
    keys = (rc[:, 0] // k) * 100000 + rc[:, 1] // k
    out = []
    for key in np.unique(keys):
        sel = rc[keys == key]
        r, c = sel.mean(axis=0)
        x, z = world.cell_center(int(r), int(c))
        n = len(sel)
        h = min(1500.0, 60.0 + 25.0 * math.sqrt(n))
        drift = h * 0.8 * min(1.5, weather.wind_speed / 10.0)
        a = math.radians(weather.wind_dir)
        out.append({"x": x, "z": z, "cells": n, "height": h, "ground": world.height_at(x, z),
                    "top_x": x + math.cos(a) * drift, "top_z": z + math.sin(a) * drift})
    return out


_LUT_POS = np.array([0.0, 0.15, 0.35, 0.55, 0.75, 0.9, 1.0])
_LUT_RGB = np.array([[0, 0, 4], [40, 11, 84], [101, 21, 110], [159, 42, 99], [212, 72, 66], [245, 125, 21], [252, 255, 164]], float)


def thermal_rgb(img: np.ndarray) -> np.ndarray:
    """Palette « inferno » avec gain automatique (comme une caméra thermique), uint8 h × w × 3."""
    lo, hi = float(np.percentile(img, 2)), float(img.max())
    hi = max(hi, lo + 8.0)
    t = np.clip((img - lo) / (hi - lo), 0, 1)
    return np.stack([np.interp(t, _LUT_POS, _LUT_RGB[:, k]) for k in range(3)], -1).astype(np.uint8)
