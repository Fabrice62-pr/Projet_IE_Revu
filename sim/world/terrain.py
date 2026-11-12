"""Calculs sur le relief : ligne de vue entre deux points (radio, capteurs) et champ de vision
(viewshed) d'un point haut, en tenant compte de la courbure terrestre et de la réfraction radio."""
from __future__ import annotations

import math

import numpy as np

EARTH_R = 6_371_000.0
K_RADIO = 4.0 / 3.0          # rayon terrestre équivalent en propagation radio (réfraction standard)


def line_of_sight(world, ax: float, az: float, ah: float, bx: float, bz: float, bh: float,
                  step: float | None = None, clearance: float = 0.0) -> bool:
    """Vrai si le segment entre A et B (hauteurs absolues ah, bh en m) passe au-dessus du relief
    (avec `clearance` m de marge, ex. 60 % de la 1re zone de Fresnel)."""
    d = math.hypot(bx - ax, bz - az)
    if d < 1.0:
        return True
    step = step or world.cell
    n = max(2, int(d / step))
    t = np.linspace(0.0, 1.0, n + 1)[1:-1]
    xs, zs = ax + (bx - ax) * t, az + (bz - az) * t
    c = np.clip(((xs - world.x0) / world.cell).astype(int), 0, world.cols - 1)
    r = np.clip(((zs - world.z0) / world.cell).astype(int), 0, world.rows - 1)
    ground = world.dem[r, c]
    s = t * d
    bulge = s * (d - s) / (2 * K_RADIO * EARTH_R)        # renflement terrestre
    ray = ah + (bh - ah) * t
    return bool(np.all(ray - bulge - clearance > ground))


def viewshed_fraction(world, x: float, z: float, mast: float, target_h: float, radius: float,
                      mask: np.ndarray | None = None, n_rays: int = 180, step_cells: int = 2) -> float:
    """Part des cellules (de `mask`, ex. forêt) à moins de `radius` m visibles depuis un mât de
    `mast` m posé en (x, z), pour une cible à `target_h` m au-dessus du sol. Lancer de rayons."""
    h0 = world.height_at(x, z) + mast
    seen = total = 0
    step = world.cell * step_cells
    n_steps = int(radius / step)
    dists = (np.arange(1, n_steps + 1) * step)
    for k in range(n_rays):
        a = 2 * math.pi * k / n_rays
        xs, zs = x + math.cos(a) * dists, z + math.sin(a) * dists
        c = ((xs - world.x0) / world.cell).astype(int)
        r = ((zs - world.z0) / world.cell).astype(int)
        ok = (c >= 0) & (c < world.cols) & (r >= 0) & (r < world.rows)
        if not ok.any():
            continue
        c, r, dd = c[ok], r[ok], dists[ok]
        g = world.dem[r, c] - dd * dd / (2 * K_RADIO * EARTH_R)
        # angle d'élévation du sol et de la cible ; visible si la cible dépasse l'horizon courant
        ang_ground = (g - h0) / dd
        horizon = np.maximum.accumulate(np.concatenate([[-np.inf], ang_ground[:-1]]))
        visible = (g + target_h - h0) / dd > horizon
        sel = mask[r, c] if mask is not None else np.ones(len(r), bool)
        seen += int((visible & sel).sum())
        total += int(sel.sum())
    return seen / total if total else 0.0
