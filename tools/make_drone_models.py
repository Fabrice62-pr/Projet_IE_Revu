"""Génère les modèles 3D (glTF binaire, .glb) de la vue monde 3D (CesiumJS), à leurs dimensions réelles.

Drones : F450 (450 mm, hélices 10"), hexacoptère 680 mm (hélices 13"), aile volante 2,12 m — coque blanche,
couleur du rôle sur la verrière et les bras avant, bras carbone, moteurs, hélices, feux de navigation (rouge à
gauche, vert à droite, flash blanc), train, caméra. Deux nœuds d'hélices : « blades » (pales, drone posé) et
« blur » (disque flou, drone en vol), affichés l'un ou l'autre par la vue 3D.

Base : bâtiment du poste de commandement (module, conteneur d'échange de batteries, panneaux solaires),
mât radio de 10 m (antenne LoRa), plot d'atterrissage (dalle, cercle jaune, H), poste de Largueurs (armoire
chargeur + passerelle LoRa / 4G, panneau solaire, mât 3 m) et manche à air (orientée selon le vent).

    python tools/make_drone_models.py        -> server/static/models/<nom>.glb

Construction avec +X vers l'avant (l'Est au cap 0), +Y vers le haut, +Z vers la droite (le Sud au cap 0), puis
rotation à l'écriture pour respecter la convention glTF 2.0 (+Z vers l'avant) : CesiumJS oriente l'avant vers
l'Est au cap 0. Origine au sol (sous le train des drones, au pied des bâtiments).
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "server" / "static" / "models"

# couleurs (r, g, b, a[, émission]) — l'émission fait briller les feux même à l'ombre
WHITE = (0.88, 0.89, 0.88, 1.0)
CARBON = (0.06, 0.06, 0.07, 1.0)
GREY = (0.42, 0.44, 0.47, 1.0)
METAL = (0.62, 0.64, 0.67, 1.0)
BATTERY = (0.20, 0.24, 0.30, 1.0)
GLASS = (0.10, 0.14, 0.20, 1.0)
BLADE = (0.10, 0.10, 0.11, 1.0)
BLUR = (0.55, 0.57, 0.60, 0.22)
RED_LED = (1.0, 0.08, 0.06, 1.0, 1.0)
GREEN_LED = (0.10, 1.0, 0.25, 1.0, 1.0)
WHITE_LED = (1.0, 1.0, 1.0, 1.0, 1.0)
CONCRETE = (0.62, 0.62, 0.60, 1.0)
CONCRETE_DARK = (0.40, 0.41, 0.41, 1.0)
PAINT_YELLOW = (0.92, 0.72, 0.10, 1.0)
PAINT_WHITE = (0.93, 0.93, 0.90, 1.0)
CLADDING = (0.86, 0.86, 0.83, 1.0)
ROOF = (0.30, 0.32, 0.33, 1.0)
SOLAR = (0.08, 0.12, 0.25, 1.0)
CONTAINER = (0.22, 0.36, 0.50, 1.0)
ORANGE = (1.0, 0.42, 0.08, 1.0)


def _rot(yaw: float = 0.0, rx: float = 0.0) -> np.ndarray:
    """Rotation autour de X (inclinaison) puis autour de Y (cap)."""
    cx, sx = math.cos(rx), math.sin(rx)
    c, s = math.cos(yaw), math.sin(yaw)
    rot_x = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], np.float32)
    rot_y = np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]], np.float32)
    return rot_y @ rot_x


class Mesh:
    """Accumule des triangles (sommets non partagés : normales à facettes) groupés par matériau."""

    def __init__(self):
        self.parts: dict[tuple, list[np.ndarray]] = {}

    def tris(self, color, tri) -> None:
        self.parts.setdefault(tuple(color), []).append(np.asarray(tri, np.float32).reshape(-1, 3, 3))

    def box(self, color, center, size, yaw=0.0, rx=0.0):
        sx, sy, sz = (s / 2 for s in size)
        v = np.array([[x, y, z] for x in (-sx, sx) for y in (-sy, sy) for z in (-sz, sz)], np.float32)
        v = v @ _rot(yaw, rx).T + np.asarray(center, np.float32)
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        out = []
        for a, b, c, d in faces:
            out += [[v[a], v[b], v[c]], [v[a], v[c], v[d]]]
        self.tris(color, out)

    def bar(self, color, a, b, w):
        """Barre de section carrée w entre les points a et b."""
        a, b = np.asarray(a, np.float32), np.asarray(b, np.float32)
        d = b - a
        length = float(np.linalg.norm(d))
        u = d / length
        ref = np.array([0, 1, 0], np.float32) if abs(u[1]) < 0.9 else np.array([1, 0, 0], np.float32)
        p = np.cross(u, ref)
        p /= np.linalg.norm(p)
        q = np.cross(u, p)
        h = w / 2
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]
        ring0 = [a + p * x + q * y for x, y in corners]
        ring1 = [b + p * x + q * y for x, y in corners]
        out = []
        for k in range(4):
            j = (k + 1) % 4
            out += [[ring0[k], ring0[j], ring1[j]], [ring0[k], ring1[j], ring1[k]]]
        out += [[ring0[0], ring0[2], ring0[1]], [ring0[0], ring0[3], ring0[2]], [ring1[0], ring1[1], ring1[2]], [ring1[0], ring1[2], ring1[3]]]
        self.tris(color, out)

    def cylinder(self, color, center, radius, height, seg=20, axis="y", r_top=None):
        """Cylindre (ou tronc de cône si r_top) d'axe vertical (« y ») ou longitudinal (« x »)."""
        cx, cy, cz = center
        h = height / 2
        rt = radius if r_top is None else r_top

        def pt(r, k, hh):
            u, v = r * math.cos(2 * math.pi * k / seg), r * math.sin(2 * math.pi * k / seg)
            return (cx + u, cy + hh, cz + v) if axis == "y" else (cx + hh, cy + u, cz + v)

        top, bot = (cx, cy + h, cz) if axis == "y" else (cx + h, cy, cz), (cx, cy - h, cz) if axis == "y" else (cx - h, cy, cz)
        out = []
        for k in range(seg):
            t0, t1, b0, b1 = pt(rt, k, h), pt(rt, k + 1, h), pt(radius, k, -h), pt(radius, k + 1, -h)
            out += [[top, t1, t0], [bot, b0, b1], [b0, t0, t1], [b0, t1, b1]]
        self.tris(color, out)

    def ellipsoid(self, color, center, radii, seg=16, rings=10, upper=False):
        cx, cy, cz = center
        rx, ry, rz = radii
        lat0 = 0.0 if upper else -math.pi / 2

        def pt(i, k):
            lat = lat0 + (math.pi / 2 - lat0) * i / rings
            lon = 2 * math.pi * k / seg
            return (cx + rx * math.cos(lat) * math.cos(lon), cy + ry * math.sin(lat), cz + rz * math.cos(lat) * math.sin(lon))

        out = []
        for i in range(rings):
            for k in range(seg):
                a, b, c, d = pt(i, k), pt(i, k + 1), pt(i + 1, k + 1), pt(i + 1, k)
                out += [[a, c, b], [a, d, c]]
        self.tris(color, out)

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
        self.tris(color, out)

    def ring(self, color, center, r_in, r_out, y0, y1, seg=40):
        """Anneau plat (marquage peint)."""
        cx, _, cz = center
        out = []
        for k in range(seg):
            a0, a1 = 2 * math.pi * k / seg, 2 * math.pi * (k + 1) / seg
            pi0, pi1 = (cx + r_in * math.cos(a0), cz + r_in * math.sin(a0)), (cx + r_in * math.cos(a1), cz + r_in * math.sin(a1))
            po0, po1 = (cx + r_out * math.cos(a0), cz + r_out * math.sin(a0)), (cx + r_out * math.cos(a1), cz + r_out * math.sin(a1))
            out += [[(pi0[0], y1, pi0[1]), (po1[0], y1, po1[1]), (po0[0], y1, po0[1])],
                    [(pi0[0], y1, pi0[1]), (pi1[0], y1, pi1[1]), (po1[0], y1, po1[1])]]
            out += [[(po0[0], y0, po0[1]), (po0[0], y1, po0[1]), (po1[0], y1, po1[1])],
                    [(po0[0], y0, po0[1]), (po1[0], y1, po1[1]), (po1[0], y0, po1[1])]]
        self.tris(color, out)


class Model:
    """Nœuds nommés (un maillage chacun), écrits en glTF binaire."""

    def __init__(self):
        self.nodes: dict[str, Mesh] = {}

    def __getitem__(self, name: str) -> Mesh:
        return self.nodes.setdefault(name, Mesh())

    def glb(self, path: Path) -> None:
        buf = bytearray()
        accessors, views, materials, meshes, nodes = [], [], [], [], []
        mat_index: dict[tuple, int] = {}
        fwd = np.array([-1.0, 1.0, 1.0], np.float32)            # (x, y, z) -> (-z, y, x) : avant +X -> +Z
        for name, mesh in self.nodes.items():
            prims = []
            for color, chunks in mesh.parts.items():
                tri = np.concatenate(chunks)                    # (n, 3, 3)
                n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
                n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
                pos = (tri.reshape(-1, 3)[:, [2, 1, 0]] * fwd).astype(np.float32)
                nor = (np.repeat(n, 3, axis=0)[:, [2, 1, 0]] * fwd).astype(np.float32)
                for arr, target in ((pos, "POSITION"), (nor, "NORMAL")):
                    while len(buf) % 4:
                        buf.append(0)
                    views.append({"buffer": 0, "byteOffset": len(buf), "byteLength": arr.nbytes, "target": 34962})
                    buf += arr.tobytes()
                    acc = {"bufferView": len(views) - 1, "componentType": 5126, "count": len(arr), "type": "VEC3"}
                    if target == "POSITION":
                        acc["min"] = pos.min(axis=0).tolist()
                        acc["max"] = pos.max(axis=0).tolist()
                    accessors.append(acc)
                if color not in mat_index:
                    rgba = list(color[:4])
                    metal = 0.6 if color in (METAL, SOLAR) else 0.05
                    mat = {"pbrMetallicRoughness": {"baseColorFactor": rgba, "metallicFactor": metal,
                                                    "roughnessFactor": 0.35 if color in (GLASS, SOLAR) else 0.65},
                           "doubleSided": True}
                    if len(color) > 4:
                        mat["emissiveFactor"] = [c * color[4] for c in color[:3]]
                    if color[3] < 1:
                        mat["alphaMode"] = "BLEND"
                    mat_index[color] = len(materials)
                    materials.append(mat)
                prims.append({"attributes": {"POSITION": len(accessors) - 2, "NORMAL": len(accessors) - 1},
                              "material": mat_index[color]})
            meshes.append({"name": name, "primitives": prims})
            nodes.append({"name": name, "mesh": len(meshes) - 1})
        while len(buf) % 4:
            buf.append(0)
        gltf = {"asset": {"version": "2.0", "generator": "make_drone_models.py"}, "scene": 0,
                "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes, "meshes": meshes,
                "materials": materials, "accessors": accessors, "bufferViews": views,
                "buffers": [{"byteLength": len(buf)}]}
        js = json.dumps(gltf, separators=(",", ":")).encode()
        js += b" " * ((4 - len(js) % 4) % 4)
        body = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(buf), 0x004E4942) + bytes(buf)
        path.write_bytes(struct.pack("<III", 0x46546C67, 2, 12 + len(body)) + body)


# ---------------------------------------------------------------------------------------------- drones
def multirotor(arms: int, span: float, prop_in: float, color, gear: float, mast=False, payload=False) -> Model:
    mdl = Model()
    m, blades, blur = mdl["body"], mdl["blades"], mdl["blur"]
    s = span / 0.45                                       # échelle par rapport au F450
    r = span / 2
    prop = prop_in * 0.0254 / 2
    yb = gear + 0.012                                     # plaque inférieure
    plate = 0.15 * s
    m.box(CARBON, (0, yb, 0), (plate, 0.006, plate), yaw=math.pi / 4)                    # plaque inférieure
    m.box(CARBON, (0, yb + 0.045, 0), (plate * 0.8, 0.006, plate * 0.8), yaw=math.pi / 4)  # plaque supérieure
    m.ellipsoid(WHITE, (0, yb + 0.048, 0), (0.095 * s, 0.045 * s, 0.072 * s), upper=True)  # coque
    m.ellipsoid(color, (0.01 * s, yb + 0.06, 0), (0.065 * s, 0.04 * s, 0.048 * s), upper=True)  # verrière (rôle)
    m.box(BATTERY, (0, yb - 0.022, 0), (0.14 * s, 0.035, 0.045 * s))                     # batterie sous le châssis
    m.cylinder(GREY, (-0.06 * s, yb + 0.11, 0), 0.003, 0.08, 6)                          # mât GPS
    m.cylinder(WHITE, (-0.06 * s, yb + 0.155, 0), 0.022, 0.012, 16)                      # récepteur GPS
    for k in range(arms):
        a = 2 * math.pi * k / arms + (math.pi / arms)
        x, z = r * math.cos(a), r * math.sin(a)
        front = math.cos(a) > 0.01
        m.bar(color if front else WHITE, (0, yb + 0.02, 0), (x, yb + 0.02, z), 0.024 * min(s, 1.3))   # bras
        m.cylinder(CARBON, (x, yb + 0.042, z), 0.019 * s ** 0.5, 0.032, 16)              # moteur (stator)
        m.cylinder(METAL, (x, yb + 0.062, z), 0.016 * s ** 0.5, 0.01, 16)                # cloche
        hub = (x, yb + 0.072, z)
        blades.box(BLADE, hub, (2 * prop, 0.004, 0.024 * s ** 0.5), yaw=a * 1.7 + k)    # hélice bipale
        blades.cylinder(METAL, hub, 0.006, 0.01, 8)
        blur.cylinder(BLUR, hub, prop, 0.002, 32)                                         # disque flou (en vol)
        if front:                                                                         # feux de navigation
            m.box(RED_LED if z < 0 else GREEN_LED, (x * 0.92, yb + 0.005, z * 0.92), (0.012, 0.01, 0.012))
    m.box(WHITE_LED, (-0.09 * s, yb + 0.03, 0), (0.012, 0.012, 0.012))                    # flash arrière
    # train d'atterrissage : 4 jambes et 2 patins
    for sz in (-1, 1):
        zz = sz * 0.085 * s
        m.box(CARBON, (0, 0.006, zz), (0.24 * s, 0.012, 0.012))
        for sx in (-1, 1):
            m.bar(CARBON, (sx * 0.06 * s, 0.01, zz), (sx * 0.035 * s, yb, zz * 0.5), 0.01)
    # caméra (thermique + visible) en nacelle sous l'avant
    m.box(CARBON, (0.07 * s, yb - 0.03, 0), (0.04, 0.04, 0.05))
    m.box(GLASS, (0.091 * s, yb - 0.03, 0), (0.004, 0.022, 0.03))
    if mast:                                                                              # antenne LoRa du relais
        m.cylinder(WHITE, (0, yb + 0.28, 0), 0.006, 0.36, 8)
        m.cylinder(color, (0, yb + 0.1, 0), 0.016, 0.03, 12)
        m.box(RED_LED, (0, yb + 0.465, 0), (0.012, 0.012, 0.012))
    if payload:                                                                           # 2 boules extinctrices (Ø 15 cm)
        for sz in (-1, 1):
            m.ellipsoid((0.85, 0.12, 0.08, 1.0), (0, yb - 0.115, sz * 0.085), (0.075, 0.075, 0.075))
            m.box(METAL, (0, yb - 0.03, sz * 0.085), (0.012, 0.05, 0.012))                # crochet de largage
    return mdl


def flying_wing(color) -> Model:
    mdl = Model()
    m, blades, blur = mdl["body"], mdl["blades"], mdl["blur"]
    b = 2.12 / 2
    y0 = 0.05                                             # posée sur le ventre
    outline = [(0.42, 0.0), (-0.12, b), (-0.30, b), (-0.28, 0.12), (-0.28, -0.12), (-0.30, -b), (-0.12, -b)]
    m.prism(WHITE, outline, y0, y0 + 0.04)                                                # aile en mousse EPP
    for sz in (-1, 1):                                                                    # gouvernes (élevons)
        m.prism(GREY, [(-0.26, sz * 0.2), (-0.30, sz * (b - 0.02)), (-0.34, sz * (b - 0.02)), (-0.30, sz * 0.2)], y0 + 0.005, y0 + 0.035)
        m.box(color, (-0.22, y0 + 0.11, sz * (b - 0.01)), (0.16, 0.14, 0.008))           # winglets
        m.box(RED_LED if sz < 0 else GREEN_LED, (-0.14, y0 + 0.02, sz * (b + 0.004)), (0.03, 0.012, 0.008))
        m.box(color, (0.0, y0 + 0.041, sz * 0.45), (0.06, 0.002, 0.5), yaw=sz * 0.5)     # bande de couleur
    m.ellipsoid(color, (0.08, y0 + 0.03, 0), (0.30, 0.07, 0.085))                        # fuselage central
    m.ellipsoid(GLASS, (0.30, y0 - 0.005, 0), (0.05, 0.04, 0.04))                        # boule caméra
    m.box(WHITE_LED, (-0.30, y0 + 0.07, 0), (0.015, 0.015, 0.015))
    m.cylinder(CARBON, (-0.29, y0 + 0.03, 0), 0.025, 0.04, 12, axis="x")                  # moteur propulsif
    hub = (-0.32, y0 + 0.03, 0)
    blades.box(BLADE, hub, (0.008, 0.30, 0.025))                                           # hélice propulsive 12"
    blur.cylinder(BLUR, hub, 0.15, 0.002, 32, axis="x")
    return mdl


def quadplane(span: float, color, payload=False) -> Model:
    """Avion à décollage vertical (quadplane 4+1) : aile droite, deux poutres portant les 4 rotors de sustentation,
    empennage en V inversé au bout des poutres, hélice propulsive à l'arrière du fuselage."""
    mdl = Model()
    m, blades, blur = mdl["body"], mdl["blades"], mdl["blur"]
    k = span / 1.9                                        # échelle par rapport à l'Éclaireur (1,9 m)
    b = span / 2
    y0 = 0.16 * k                                         # hauteur de l'aile (posé sur ses patins)
    c = 0.26 * k                                          # corde
    m.prism(WHITE, [(0.06 * k, 0.0), (0.05 * k, b), (0.05 * k - c * 0.8, b), (0.06 * k - c, 0.0)], y0, y0 + 0.025 * k)
    m.prism(WHITE, [(0.06 * k, 0.0), (0.06 * k - c, 0.0), (0.05 * k - c * 0.8, -b), (0.05 * k, -b)], y0, y0 + 0.025 * k)
    for sz in (-1, 1):
        m.prism(GREY, [(0.05 * k - c * 0.7, sz * 0.45 * b), (0.05 * k - c * 0.8, sz * 0.97 * b),
                       (0.05 * k - c * 0.95, sz * 0.97 * b), (0.06 * k - c, sz * 0.45 * b)], y0 + 0.004, y0 + 0.02 * k)   # ailerons
        m.box(RED_LED if sz < 0 else GREEN_LED, (0.0, y0 + 0.012 * k, sz * (b + 0.004)), (0.03, 0.012, 0.008))
        m.box(color, (-0.05 * k, y0 + 0.026 * k, sz * 0.62 * b), (0.08 * k, 0.002, 0.18 * k))      # bande de couleur
        zb = sz * 0.30 * span                             # poutre porte-rotors
        xf, xr = 0.42 * k, -0.62 * k
        m.bar(CARBON, (xf, y0 - 0.01, zb), (xr, y0 - 0.01, zb), 0.03 * k)
        for xm in (xf, xr - 0.0):                         # rotors de sustentation avant et arrière
            xm = xm if xm == xf else -0.36 * k
            m.cylinder(CARBON, (xm, y0 + 0.012, zb), 0.024 * k ** 0.5, 0.035 * k, 16)
            hub = (xm, y0 + 0.04 * k, zb)
            prop = 0.165 * k
            blades.box(BLADE, hub, (2 * prop, 0.004, 0.03 * k ** 0.5), yaw=0.6 + xm)
            blades.cylinder(METAL, hub, 0.007, 0.012, 8)
            blur.cylinder(BLUR, hub, prop, 0.002, 32)
        # empennage en V inversé au bout des poutres
        m.box(color, (xr + 0.06 * k, y0 - 0.05 * k, zb * 0.8), (0.14 * k, 0.006, 0.22 * k), rx=sz * 0.6)
        m.box(CARBON, (xr * 0.2, y0 * 0.45, zb), (0.012, y0 * 0.9, 0.012))                        # jambe du train
        m.box(CARBON, (xr * 0.2, 0.006, zb), (0.42 * k, 0.012, 0.016))                             # patin
    m.ellipsoid(WHITE, (0.0, y0 + 0.005, 0), (0.55 * k, 0.075 * k, 0.07 * k))                   # fuselage
    m.ellipsoid(color, (0.22 * k, y0 + 0.05 * k, 0), (0.16 * k, 0.045 * k, 0.05 * k), upper=True)   # verrière (rôle)
    m.ellipsoid(GLASS, (0.40 * k, y0 - 0.055 * k, 0), (0.045 * k, 0.045 * k, 0.045 * k))        # boule caméra
    m.box(WHITE_LED, (-0.5 * k, y0 + 0.07 * k, 0), (0.015, 0.015, 0.015))
    m.cylinder(CARBON, (-0.56 * k, y0 + 0.005, 0), 0.028 * k, 0.05 * k, 12, axis="x")            # moteur propulsif
    hub = (-0.6 * k, y0 + 0.005, 0)
    blades.box(BLADE, hub, (0.008, 0.28 * k, 0.025))
    blur.cylinder(BLUR, hub, 0.14 * k, 0.002, 32, axis="x")
    if payload:                                                                           # 2 boules extinctrices (Ø 15 cm)
        for sx in (-1, 1):
            m.ellipsoid((0.85, 0.12, 0.08, 1.0), (sx * 0.11 * k, y0 - 0.12, 0), (0.075, 0.075, 0.075))
            m.box(METAL, (sx * 0.11 * k, y0 - 0.05, 0), (0.012, 0.04, 0.012))                    # crochet de largage
    return mdl


# ---------------------------------------------------------------------------------------------- base
def landing_pad() -> Model:
    """Plot d'atterrissage 3,6 m : dalle, cercle jaune, H blanc."""
    mdl = Model()
    m = mdl["body"]
    m.box(CONCRETE_DARK, (0, -0.25, 0), (3.6, 0.53, 3.6))
    m.ring(PAINT_YELLOW, (0, 0, 0), 1.45, 1.62, 0.0, 0.034)
    for sz in (-1, 1):
        m.box(PAINT_WHITE, (0, 0.017, sz * 0.38), (1.1, 0.034, 0.16))
    m.box(PAINT_WHITE, (0, 0.017, 0), (0.16, 0.034, 0.62))
    return mdl


def command_post() -> Model:
    """Poste de commandement : bâtiment modulaire 12 x 6 m (façade sud vers l'aire), conteneur d'échange de
    batteries, panneaux solaires sur le toit. Socle enterré : le bâtiment reste posé sur une pente."""
    mdl = Model()
    m = mdl["body"]
    m.box(CONCRETE, (0, -0.85, 0), (13.0, 2.0, 7.0))                                      # socle
    m.box(CLADDING, (0, 1.65, 0), (12.0, 3.0, 6.0))                                       # module
    m.box(ROOF, (0, 3.25, 0), (12.4, 0.2, 6.4))                                           # toit
    for sz in (-1, 1):
        for k in range(5):
            if sz > 0 and k == 2:
                continue
            m.box(GLASS, (-4.8 + 2.4 * k, 1.9, sz * 3.01), (1.4, 1.1, 0.04))              # fenêtres
    m.box(GREY, (0, 1.2, 3.02), (1.0, 2.1, 0.05))                                         # porte (face à l'aire)
    m.box(ROOF, (0, 2.45, 3.4), (2.4, 0.08, 0.9))                                         # auvent
    for k in range(4):                                                                    # panneaux solaires (vers le sud)
        m.box(SOLAR, (-4.5 + 3.0 * k, 3.75, 0.8), (2.0, 0.05, 3.4), rx=math.radians(-25))
        m.box(METAL, (-4.5 + 3.0 * k, 3.5, -0.3), (0.06, 0.4, 0.06))
    m.box(GREY, (4.5, 3.65, -2.2), (1.0, 0.6, 0.8))                                       # climatisation
    # conteneur 20 pieds (échange et charge des batteries), à l'est du bâtiment
    cx = 10.5
    m.box(CONCRETE, (cx, -0.6, 0.5), (6.5, 1.4, 2.8))
    m.box(CONTAINER, (cx, 1.4, 0.5), (6.06, 2.59, 2.44))
    for k in range(18):
        x = cx - 2.85 + k * 0.335
        for sz in (-1, 1):
            m.box(CONTAINER, (x, 1.4, 0.5 + sz * 1.235), (0.08, 2.4, 0.04))               # ondulations
    m.box(GREY, (cx + 3.04, 1.4, 0.5), (0.04, 2.4, 2.2))                                  # portes
    return mdl


def radio_mast(height: float) -> Model:
    """Mât treillis triangulaire, antenne LoRa (fibre de verre) au sommet, feu de balisage, armoire au pied."""
    mdl = Model()
    m = mdl["body"]
    m.box(CONCRETE, (0, -0.35, 0), (1.4, 0.8, 1.4))
    legs = [(0.25 * math.cos(a), 0.25 * math.sin(a)) for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)]
    for x, z in legs:
        m.bar(METAL, (x, 0.05, z), (x * 0.6, height, z * 0.6), 0.04)
    k = 0.0
    while k < height:
        f = 1 - 0.4 * k / height
        f2 = 1 - 0.4 * min(height, k + 1.0) / height
        for j in range(3):
            (x0, z0), (x1, z1) = legs[j], legs[(j + 1) % 3]
            m.bar(METAL, (x0 * f, k + 0.1, z0 * f), (x1 * f, k + 0.1, z1 * f), 0.02)                 # entretoise
            m.bar(METAL, (x0 * f, k + 0.1, z0 * f), (x1 * f2, min(height, k + 1.0), z1 * f2), 0.015)  # diagonale
        k += 1.0
    m.cylinder(WHITE, (0, height + 0.9, 0), 0.025, 1.8, 10)                               # antenne LoRa
    m.ellipsoid(RED_LED, (0, height + 1.85, 0), (0.06, 0.06, 0.06))
    m.box(CLADDING, (0.9, 0.7, 0), (0.5, 1.4, 0.8))                                       # armoire (passerelle, onduleur)
    return mdl


def drone_post() -> Model:
    """Poste de Largueurs (le plot est à part) : armoire chargeur + passerelle LoRa / 4G, panneau solaire,
    mât de 3 m, au nord du plot."""
    mdl = Model()
    m = mdl["body"]
    m.box(CONCRETE, (0, -0.2, -3.0), (2.8, 0.5, 1.6))
    m.box(CLADDING, (-0.6, 0.7, -3.0), (0.8, 1.4, 0.5))                                   # armoire
    m.box(GREY, (-0.6, 0.7, -2.74), (0.7, 1.3, 0.02))
    m.box(GREEN_LED, (-0.35, 1.25, -2.73), (0.04, 0.04, 0.01))
    m.box(SOLAR, (0.6, 1.4, -3.0), (1.0, 0.04, 1.7), rx=math.radians(-30), yaw=math.pi / 2)  # panneau (vers le sud)
    m.bar(METAL, (0.6, 0.05, -3.2), (0.6, 1.35, -3.0), 0.05)
    m.bar(METAL, (1.25, 0.05, -3.3), (1.25, 3.0, -3.3), 0.06)                              # mât
    m.cylinder(WHITE, (1.25, 3.5, -3.3), 0.018, 1.0, 8)                                    # antenne
    m.ellipsoid(RED_LED, (1.25, 4.03, -3.3), (0.04, 0.04, 0.04))
    return mdl


def windsock() -> Model:
    """Manche à air sur mât de 5 m ; la manche pointe vers l'avant (+X), la vue 3D l'oriente selon le vent."""
    mdl = Model()
    m = mdl["body"]
    m.box(CONCRETE, (0, -0.2, 0), (0.6, 0.5, 0.6))
    m.cylinder(METAL, (0, 2.5, 0), 0.04, 5.0, 10)
    r = 0.3
    for k, col in enumerate((ORANGE, PAINT_WHITE, ORANGE, PAINT_WHITE, ORANGE)):
        r2 = r - 0.04
        m.cylinder(col, (0.25 + 0.3 * k, 4.85 - 0.05 * k, 0), r, 0.3, 16, axis="x", r_top=r2)
        r = r2
    return mdl


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    models = {
        "eclaireur": quadplane(1.9, (0.27, 0.76, 0.85, 1.0)),
        "relais": multirotor(4, 0.45, 10, (0.50, 0.82, 0.55, 1.0), gear=0.09, mast=True),
        "largueur": quadplane(2.6, (1.0, 0.61, 0.29, 1.0), payload=True),
        "sentinelle": flying_wing((0.66, 0.55, 0.96, 1.0)),
        "plot": landing_pad(),
        "base_pc": command_post(),
        "mat_radio": radio_mast(10.0),
        "poste": drone_post(),
        "manche_a_air": windsock(),
    }
    for name, mdl in models.items():
        p = OUT / f"{name}.glb"
        mdl.glb(p)
        print(f"{p.relative_to(OUT.parent.parent.parent)} : {p.stat().st_size / 1024:.0f} Ko")


if __name__ == "__main__":
    main()
