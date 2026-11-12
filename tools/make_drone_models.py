"""Génère les modèles 3D (glTF binaire, .glb) des drones pour la vue monde 3D (CesiumJS), à leurs
dimensions réelles : F450 (450 mm, hélices 10"), hexacoptère 680 mm (hélices 13"), aile volante
2,12 m. Formes simplifiées (boîtes, cylindres, prismes), sans texture.

    python tools/make_drone_models.py        -> server/static/models/<rôle>.glb

Construction avec +X vers l'avant et +Y vers le haut, puis rotation à l'écriture pour respecter la
convention glTF 2.0 (+Z vers l'avant, +Y vers le haut) : CesiumJS oriente l'avant vers l'Est au cap 0.
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "server" / "static" / "models"

DARK = (0.10, 0.11, 0.12, 1.0)
GREY = (0.45, 0.47, 0.50, 1.0)
PROP = (0.75, 0.78, 0.80, 0.35)


class Mesh:
    """Accumule des triangles (sommets non partagés : normales à facettes) groupés par matériau."""

    def __init__(self):
        self.parts: dict[tuple, list[np.ndarray]] = {}

    def tris(self, color, tri: np.ndarray) -> None:
        self.parts.setdefault(tuple(color), []).append(np.asarray(tri, np.float32).reshape(-1, 3, 3))

    def box(self, color, center, size, yaw=0.0):
        cx, cy, cz = center
        sx, sy, sz = (s / 2 for s in size)
        v = np.array([[x, y, z] for x in (-sx, sx) for y in (-sy, sy) for z in (-sz, sz)], np.float32)
        c, s = math.cos(yaw), math.sin(yaw)
        v = v @ np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]], np.float32).T + np.array([cx, cy, cz], np.float32)
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        out = []
        for a, b, cc, d in faces:
            out += [[v[a], v[b], v[cc]], [v[a], v[cc], v[d]]]
        self.tris(color, np.array(out))

    def cylinder(self, color, center, radius, height, seg=20):
        cx, cy, cz = center
        h = height / 2
        ring = [(cx + radius * math.cos(2 * math.pi * k / seg), cz + radius * math.sin(2 * math.pi * k / seg)) for k in range(seg)]
        out = []
        for k in range(seg):
            (x0, z0), (x1, z1) = ring[k], ring[(k + 1) % seg]
            top0, top1, bot0, bot1 = (x0, cy + h, z0), (x1, cy + h, z1), (x0, cy - h, z0), (x1, cy - h, z1)
            out += [[(cx, cy + h, cz), top1, top0], [(cx, cy - h, cz), bot0, bot1], [bot0, top0, top1], [bot0, top1, bot1]]
        self.tris(color, np.array(out, np.float32))

    def prism(self, color, outline, y0, y1):
        """Polygone (x, z) étoilé depuis son premier point, extrudé entre y0 et y1."""
        p = outline
        out = []
        for k in range(1, len(p) - 1):
            a, b, c = p[0], p[k], p[k + 1]
            out.append([(a[0], y1, a[1]), (c[0], y1, c[1]), (b[0], y1, b[1])])
            out.append([(a[0], y0, a[1]), (b[0], y0, b[1]), (c[0], y0, c[1])])
        for k in range(len(p)):
            a, b = p[k], p[(k + 1) % len(p)]
            out += [[(a[0], y0, a[1]), (a[0], y1, a[1]), (b[0], y1, b[1])], [(a[0], y0, a[1]), (b[0], y1, b[1]), (b[0], y0, b[1])]]
        self.tris(color, np.array(out, np.float32))

    def glb(self, path: Path) -> None:
        buf = bytearray()
        accessors, views, prims, materials = [], [], [], []
        for color, chunks in self.parts.items():
            tri = np.concatenate(chunks)                          # (n, 3, 3)
            n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
            fwd = np.array([-1.0, 1.0, 1.0], np.float32)           # (x, y, z) -> (-z, y, x) : avant +X -> +Z
            pos = (tri.reshape(-1, 3)[:, [2, 1, 0]] * fwd).astype(np.float32)
            nor = (np.repeat(n, 3, axis=0)[:, [2, 1, 0]] * fwd).astype(np.float32)
            for arr, target in ((pos, "POSITION"), (nor, "NORMAL")):
                while len(buf) % 4:
                    buf.append(0)
                views.append({"buffer": 0, "byteOffset": len(buf), "byteLength": arr.nbytes, "target": 34962})
                buf += arr.astype(np.float32).tobytes()
                acc = {"bufferView": len(views) - 1, "componentType": 5126, "count": len(arr), "type": "VEC3"}
                if target == "POSITION":
                    acc["min"] = pos.min(axis=0).tolist()
                    acc["max"] = pos.max(axis=0).tolist()
                accessors.append(acc)
            mat = {"pbrMetallicRoughness": {"baseColorFactor": list(color), "metallicFactor": 0.1, "roughnessFactor": 0.7},
                   "doubleSided": True}
            if color[3] < 1:
                mat["alphaMode"] = "BLEND"
            materials.append(mat)
            prims.append({"attributes": {"POSITION": len(accessors) - 2, "NORMAL": len(accessors) - 1},
                          "material": len(materials) - 1})
        while len(buf) % 4:
            buf.append(0)
        gltf = {"asset": {"version": "2.0", "generator": "make_drone_models.py"}, "scene": 0,
                "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}], "meshes": [{"primitives": prims}],
                "materials": materials, "accessors": accessors, "bufferViews": views,
                "buffers": [{"byteLength": len(buf)}]}
        js = json.dumps(gltf, separators=(",", ":")).encode()
        js += b" " * ((4 - len(js) % 4) % 4)
        body = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(buf), 0x004E4942) + bytes(buf)
        path.write_bytes(struct.pack("<III", 0x46546C67, 2, 12 + len(body)) + body)


def multirotor(arms: int, span: float, prop_in: float, color, mast=False, payload=False) -> Mesh:
    m = Mesh()
    r = span / 2
    prop = prop_in * 0.0254 / 2
    m.box(DARK, (0, 0, 0), (0.14 * span / 0.45, 0.05, 0.14 * span / 0.45), yaw=math.pi / 4)   # plateau central
    m.box(color, (0.02, 0.045, 0), (0.12, 0.04, 0.08))                                        # électronique (couleur du rôle)
    for k in range(arms):
        a = 2 * math.pi * k / arms + (math.pi / arms)
        x, z = r * math.cos(a), r * math.sin(a)
        m.box(GREY, (x / 2, 0, z / 2), (r, 0.022, 0.022), yaw=-a)                             # bras
        m.cylinder(DARK, (x, 0.025, z), 0.016, 0.03)                                           # moteur
        m.cylinder(PROP, (x, 0.045, z), prop, 0.004, 28)                                       # disque d'hélice
    m.box(color, (0.12 * span / 0.45, 0.0, 0), (0.03, 0.03, 0.03))                            # repère avant
    for s in (-1, 1):                                                                         # train d'atterrissage
        m.box(DARK, (0, -0.07, s * 0.07), (0.18, 0.01, 0.01))
    if mast:                                                                                  # antenne LoRa du relais
        m.cylinder(GREY, (0, 0.17, 0), 0.006, 0.25, 8)
        m.cylinder(color, (0, 0.30, 0), 0.012, 0.02, 10)
    if payload:                                                                               # 2 boules extinctrices
        for s in (-1, 1):
            m.cylinder((0.85, 0.15, 0.10, 1.0), (0, -0.11, s * 0.08), 0.07, 0.12, 16)
    return m


def flying_wing(color) -> Mesh:
    m = Mesh()
    b = 2.12 / 2
    outline = [(0.42, 0.0), (-0.12, b), (-0.30, b), (-0.28, 0.12), (-0.28, -0.12), (-0.30, -b), (-0.12, -b)]
    m.prism((0.85, 0.86, 0.84, 1.0), outline, -0.025, 0.025)
    m.box(color, (0.08, 0.05, 0), (0.45, 0.07, 0.16))                                         # fuselage central
    for s in (-1, 1):
        m.box(color, (-0.22, 0.07, s * (b - 0.02)), (0.16, 0.14, 0.008))                      # winglets
    m.cylinder(PROP, (-0.33, 0.0, 0), 0.15, 0.004, 24)                                         # hélice propulsive (disque)
    return m


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    models = {
        "eclaireur": multirotor(4, 0.45, 10, (0.27, 0.76, 0.85, 1.0)),
        "relais": multirotor(4, 0.45, 10, (0.50, 0.82, 0.55, 1.0), mast=True),
        "largueur": multirotor(6, 0.68, 13, (1.0, 0.61, 0.29, 1.0), payload=True),
        "sentinelle": flying_wing((0.66, 0.55, 0.96, 1.0)),
    }
    for name, mesh in models.items():
        p = OUT / f"{name}.glb"
        mesh.glb(p)
        print(f"{p.relative_to(OUT.parent.parent.parent)} : {p.stat().st_size / 1024:.0f} Ko")


if __name__ == "__main__":
    main()
