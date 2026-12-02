"""Génère les modèles 3D (.glb) des moyens au sol pour les vues embarquées (FPV, TPV) et la vue 3D : camion-citerne
feux de forêt, 4x4 (gardes, police), ambulance, base avancée, grumier, camionnette, équipiers à pied. Dimensions réelles,
mêmes conventions que tools/make_drone_models.py (avant vers +X, origine au sol).

    python tools/make_ground_models.py        -> server/static/models/<nom>.glb
"""
from __future__ import annotations

import math

from make_drone_models import (CARBON, CLADDING, CONTAINER, GLASS, GREY, METAL, ORANGE, OUT, PAINT_WHITE, PAINT_YELLOW,
                               RED_LED, WHITE_LED, Mesh, Model)

RED = (0.78, 0.07, 0.06, 1.0)
GREEN = (0.17, 0.36, 0.20, 1.0)
BLUE = (0.10, 0.22, 0.52, 1.0)
WOOD = (0.48, 0.33, 0.19, 1.0)
TYRE = (0.05, 0.05, 0.05, 1.0)
BLUE_LED = (0.15, 0.35, 1.0, 1.0, 1.0)
AMBER_LED = (1.0, 0.65, 0.10, 1.0, 1.0)


def wheel(m: Mesh, x: float, z: float, r: float, w: float, seg: int = 18) -> None:
    """Roue d'axe transversal, posée sur le sol."""
    for color, rr, ww in ((TYRE, r, w), (METAL, r * 0.55, w + 0.02)):
        out = []
        for k in range(seg):
            p = [(x + rr * math.cos(a), r + rr * math.sin(a)) for a in (2 * math.pi * k / seg, 2 * math.pi * (k + 1) / seg)]
            for s in (-1, 1):
                out.append([(x, r, z + s * ww / 2), (*p[0], z + s * ww / 2), (*p[1], z + s * ww / 2)])
            a, b, c, d = (*p[0], z - ww / 2), (*p[1], z - ww / 2), (*p[0], z + ww / 2), (*p[1], z + ww / 2)
            out += [[a, b, d], [a, d, c]]
        m.tris(color, out)


def lights(m: Mesh, front: float, rear: float, y: float, half: float) -> None:
    for s in (-1, 1):
        m.box(WHITE_LED, (front, y, s * half), (0.04, 0.16, 0.26))
        m.box(RED_LED, (rear, y, s * half), (0.04, 0.16, 0.2))


def fire_engine() -> Model:
    """Camion-citerne feux de forêt (CCF 4000) : 6,6 x 2,4 x 3,1 m, cabine double, citerne, lance canon."""
    mdl = Model()
    m = mdl["body"]
    m.box(CARBON, (0, 0.75, 0), (6.3, 0.35, 1.5))
    m.box(RED, (2.0, 1.75, 0), (2.3, 1.75, 2.3))                                  # cabine
    m.box(GLASS, (3.16, 2.15, 0), (0.03, 0.75, 2.0))
    for s in (-1, 1):
        m.box(GLASS, (2.05, 2.2, s * 1.155), (1.8, 0.6, 0.02))
    m.box(PAINT_WHITE, (2.0, 1.15, 0), (2.34, 0.16, 2.34))
    m.box(CARBON, (3.25, 0.75, 0), (0.3, 0.4, 2.3))                               # pare-chocs
    m.box(RED, (-1.25, 1.75, 0), (3.9, 1.7, 2.35))                                # citerne et coffres
    m.box(PAINT_YELLOW, (-1.25, 1.35, 0), (3.94, 0.18, 2.39))
    for s in (-1, 1):
        for x in (-2.5, -1.3, -0.1):
            m.box(METAL, (x, 1.95, s * 1.185), (1.0, 0.9, 0.02))
    m.box(GREY, (-1.25, 2.66, 0), (3.7, 0.1, 2.1))
    m.cylinder(METAL, (-0.4, 2.9, 0), 0.12, 0.4, 14)                              # lance canon
    m.bar(RED, (-0.4, 3.05, 0), (0.6, 3.25, 0), 0.1)
    for s in (-1, 1):
        m.box(BLUE_LED, (2.5, 2.72, s * 0.8), (0.3, 0.18, 0.4))
        for x in (2.1, -2.0):
            wheel(m, x, s * 1.0, 0.58, 0.4)
    lights(m, 3.42, -3.22, 1.1, 0.9)
    return mdl


def light_vehicle(body, stripe, beacon, box: bool = False) -> Model:
    """4x4 (4,7 x 1,85 x 1,9 m) ; `box` : fourgon (5,6 x 2,0 x 2,6 m)."""
    mdl = Model()
    m = mdl["body"]
    ln, wd, top = (5.6, 2.0, 2.6) if box else (4.7, 1.85, 1.85)
    m.box(CARBON, (0, 0.5, 0), (ln - 0.3, 0.25, wd - 0.5))
    m.box(body, (0, 0.85, 0), (ln, 0.65, wd))
    if box:
        m.box(body, (-0.75, 1.75, 0), (ln - 1.5, top - 0.9, wd))
        m.box(GLASS, (1.45, 1.55, 0), (0.6, 0.7, wd - 0.2))
    else:
        m.box(body, (-0.5, 1.5, 0), (3.4, 0.7, wd - 0.1))
        m.box(GLASS, (1.22, 1.5, 0), (0.04, 0.5, wd - 0.3))
        for s in (-1, 1):
            m.box(GLASS, (-0.5, 1.55, s * (wd / 2 - 0.04)), (2.9, 0.42, 0.02))
    m.box(stripe, (0, 0.95, 0), (ln - 0.4, 0.16, wd + 0.02))
    for s in (-1, 1):
        m.box(beacon, (0.4, top + 0.06, s * 0.4), (0.3, 0.14, 0.5))
        for x in (ln * 0.31, -ln * 0.31):
            wheel(m, x, s * (wd / 2 - 0.14), 0.38, 0.28)
    lights(m, ln / 2 + 0.01, -ln / 2 - 0.01, 0.95, wd / 2 - 0.25)
    return mdl


def ambulance() -> Model:
    mdl = light_vehicle(PAINT_WHITE, ORANGE, BLUE_LED, box=True)
    m = mdl["body"]
    for s in (-1, 1):                                                             # croix sur les flancs
        m.box(RED, (-0.9, 1.9, s * 1.01), (0.7, 0.2, 0.02))
        m.box(RED, (-0.9, 1.9, s * 1.01), (0.2, 0.7, 0.02))
    return mdl


def forward_base() -> Model:
    """Base avancée mobile : 4x4 et remorque, plots d'envol, mât radio."""
    mdl = light_vehicle(CLADDING, CONTAINER, AMBER_LED)
    m = mdl["body"]
    m.box(CONTAINER, (-4.3, 0.95, 0), (3.0, 0.7, 1.9))
    m.bar(METAL, (-2.8, 0.6, 0), (-2.3, 0.6, 0), 0.08)
    for x in (-5.0, -3.6):
        m.ring(PAINT_YELLOW, (x, 0, 0), 0.4, 0.5, 1.31, 1.33)
    m.bar(METAL, (-2.95, 1.3, 0.7), (-2.95, 4.2, 0.7), 0.06)
    m.cylinder(WHITE, (-2.95, 4.7, 0.7), 0.02, 1.0, 8)
    for s in (-1, 1):
        wheel(m, -4.3, s * 0.95, 0.36, 0.24)
    return mdl


def log_truck() -> Model:
    mdl = Model()
    m = mdl["body"]
    m.box(CARBON, (-0.6, 0.85, 0), (8.6, 0.3, 1.2))
    m.box((0.75, 0.55, 0.15, 1.0), (3.1, 1.85, 0), (1.9, 1.8, 2.3))
    m.box(GLASS, (4.06, 2.2, 0), (0.03, 0.7, 2.0))
    for k, (y, z) in enumerate([(1.25, -0.7), (1.25, 0.0), (1.25, 0.7), (1.8, -0.35), (1.8, 0.35), (2.3, 0.0)]):
        m.cylinder(WOOD, (-1.7, y, z), 0.3, 6.0 - 0.2 * (k % 3), 12, axis="x")
    for s in (-1, 1):
        for x in (-4.0, -1.7, 0.6):
            m.bar(METAL, (x, 0.9, s * 1.08), (x, 2.5, s * 1.08), 0.08)
        for x in (3.0, -2.6, -3.8):
            wheel(m, x, s * 0.95, 0.52, 0.36)
    lights(m, 4.07, -4.9, 1.1, 0.9)
    return mdl


def person(color) -> Model:
    """Équipier debout (1,78 m), casque et tenue à la couleur du service."""
    mdl = Model()
    m = mdl["body"]
    for s in (-1, 1):
        m.box((0.10, 0.11, 0.13, 1.0), (0, 0.42, s * 0.1), (0.17, 0.84, 0.15))
        m.box(color, (0.02, 1.15, s * 0.27), (0.13, 0.6, 0.12))
    m.box(color, (0, 1.16, 0), (0.24, 0.64, 0.42))
    m.box(PAINT_YELLOW, (0, 1.12, 0), (0.255, 0.07, 0.435))
    m.ellipsoid((0.72, 0.53, 0.42, 1.0), (0, 1.6, 0), (0.1, 0.13, 0.1), 10, 8)
    m.ellipsoid(color, (0, 1.64, 0), (0.14, 0.14, 0.14), 10, 6, upper=True)
    return mdl


def main() -> None:
    models = {
        "fourgon": fire_engine(),
        "garde": light_vehicle(GREEN, PAINT_WHITE, AMBER_LED),
        "police": light_vehicle(PAINT_WHITE, BLUE, BLUE_LED),
        "ambulance": ambulance(),
        "base_avancee": forward_base(),
        "grumier": log_truck(),
        "camionnette": light_vehicle((0.35, 0.33, 0.31, 1.0), GREY, GREY, box=True),
        "pompier": person((0.80, 0.16, 0.10, 1.0)),
        "agent_garde": person((0.20, 0.42, 0.24, 1.0)),
        "agent_police": person((0.14, 0.28, 0.62, 1.0)),
        "secouriste": person((0.86, 0.87, 0.88, 1.0)),
        "civil": person((0.55, 0.42, 0.30, 1.0)),
    }
    for name, mdl in models.items():
        p = OUT / f"{name}.glb"
        mdl.glb(p)
        print(f"{name}.glb : {p.stat().st_size / 1024:.0f} Ko")


if __name__ == "__main__":
    main()
