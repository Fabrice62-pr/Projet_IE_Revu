"""Programme embarqué du drone (Raspberry Pi) : caméras -> détection -> géolocalisation -> alerte MAVLink.

    Sur le drone (Pixhawk sur le port série, MLX90640 en I2C, Camera Module 3, AI Kit Hailo-8L) :
        python -m onboard --source mlx90640 --visible picam --model modeles/feu_fumee.hef \\
                          --mavlink /dev/serial0 --baud 921600 --terrain monde/ifrane
    Avec la simulation (sections « mavlink » et « compagnon » de data/sim/config.json) :
        python -m onboard --source udp:0.0.0.0:5600 --mavlink udpin:0.0.0.0:14580 --sysid 3 --terrain data/world/ifrane
    Essai de la vision sur un dossier d'images (sans autopilote) :
        python -m onboard --source none --visible dossier:images/ --sans-autopilote

Caméra thermique (MLX90640) : point chaud (onboard/detection.py, même code que la simulation).
Caméra visible : YOLO feu / fumée (onboard/vision.py ; Hailo-8L ou processeur).
Position, cap, altitude : télémétrie de l'autopilote (GLOBAL_POSITION_INT, ATTITUDE, TERRAIN_REPORT).
Géolocalisation : rayon du pixel lancé sur le relief embarqué (--terrain), sinon sol plat.
Alertes : STATUSTEXT « FEU lat lon T°C d<m> » (thermique) ou « FUMEE|FEUV lat lon c<conf> d<m> » (visible),
émises par le calculateur de bord (composant 191) ; une même zone n'est signalée qu'une fois par minute.
"""
from __future__ import annotations

import argparse
import math
import os
import time

from .detection import find_hotspot, geolocate


class Autopilot:
    """Dernière position connue de l'autopilote et envoi des alertes (pymavlink)."""

    def __init__(self, url: str, baud: int, sysid: int | None):
        os.environ.setdefault("MAVLINK20", "1")
        from pymavlink import mavutil
        self.mavutil = mavutil
        self.conn = mavutil.mavlink_connection(url, baud=baud, source_system=sysid or 1, source_component=191)
        self.sysid = sysid
        self.lat = self.lon = None
        self.alt_amsl = None
        self.rel_alt = 0.0
        self.terrain_h = None
        self.heading = 0.0

    def poll(self) -> None:
        while True:
            try:
                m = self.conn.recv_match(blocking=False)
            except OSError:                           # liaison perdue (Windows : connexion réinitialisée)
                return
            if m is None:
                return
            if self.sysid and m.get_srcSystem() != self.sysid:
                continue
            t = m.get_type()
            if t == "GLOBAL_POSITION_INT":
                self.lat, self.lon = m.lat / 1e7, m.lon / 1e7
                self.alt_amsl = m.alt / 1000.0
                self.rel_alt = m.relative_alt / 1000.0
                if m.hdg != 65535:
                    self.heading = m.hdg / 100.0
            elif t == "ATTITUDE":
                self.heading = math.degrees(m.yaw) % 360.0
            elif t == "TERRAIN_REPORT" and m.current_height > 0:
                self.terrain_h = m.current_height

    @property
    def height_agl(self) -> float:
        return self.terrain_h if self.terrain_h is not None else self.rel_alt

    def alert(self, text: str) -> None:
        try:
            self.conn.mav.statustext_send(self.mavutil.mavlink.MAV_SEVERITY_ALERT, text.encode("ascii", "replace")[:50])
        except OSError:
            print("alerte non transmise (liaison autopilote indisponible)")


class Locator:
    """Pixel -> position au sol : relief embarqué si disponible, sinon sol plat."""

    def __init__(self, fc: Autopilot | None, terrain):
        self.fc, self.terrain = fc, terrain

    def __call__(self, col, row, w, h, fov_x, fov_y, pitch):
        fc = self.fc
        if fc is None or fc.lat is None:
            return None
        pos = None
        if self.terrain is not None and fc.alt_amsl is not None:
            pos = self.terrain.geolocate(fc.lat, fc.lon, fc.alt_amsl, fc.heading, pitch, col, row, w, h, fov_x, fov_y)
        if pos is None:
            pos = geolocate(fc.lat, fc.lon, fc.height_agl, fc.heading, pitch, col, row, w, h, fov_x, fov_y)
        return pos


class Dedup:
    """Une même zone (60 m) n'est signalée qu'une fois par minute et par type d'alerte."""

    def __init__(self):
        self.seen: list[tuple[str, float, float, float]] = []

    def new(self, kind: str, lat: float, lon: float) -> bool:
        now = time.monotonic()
        self.seen = [s for s in self.seen if now - s[3] < 60]
        if any(k == kind and math.hypot((lat - a) * 110_900, (lon - b) * 92_000) < 60 for k, a, b, _ in self.seen):
            return False
        self.seen.append((kind, lat, lon, now))
        return True


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m onboard", description=__doc__.split("\n")[0])
    ap.add_argument("--source", default="mlx90640", help="caméra thermique : mlx90640 | udp:hôte:port | none")
    ap.add_argument("--fov", default="55x35", help="champ du MLX90640 (BAA : 55x35, BAB : 110x75)")
    ap.add_argument("--pitch", type=float, default=-45.0, help="inclinaison de la caméra thermique (°)")
    ap.add_argument("--visible", default="none", help="caméra visible : picam | dossier:CHEMIN | none")
    ap.add_argument("--model", default="server/data/models/ref/feu_fumee_uav_yolo26m.pt",
                    help="modèle YOLO (.pt, .onnx, ou .hef pour Hailo-8L)")
    ap.add_argument("--conf", type=float, default=0.35, help="seuil de confiance YOLO")
    ap.add_argument("--cam-fov", default="66x41", help="champ de la caméra visible (Camera Module 3 : 66x41)")
    ap.add_argument("--cam-pitch", type=float, default=-20.0, help="inclinaison de la caméra visible (°)")
    ap.add_argument("--periode-visible", type=float, default=1.0, help="secondes entre deux analyses visibles")
    ap.add_argument("--mavlink", default="/dev/serial0", help="liaison autopilote (série ou udpin:...)")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--sysid", type=int, default=None, help="identifiant système de l'autopilote (lien partagé)")
    ap.add_argument("--terrain", default=None, help="dossier du paquet monde (grids.npz, meta.json)")
    ap.add_argument("--sans-autopilote", action="store_true", help="essai des détections seules (sans géolocalisation)")
    ap.add_argument("--max-images", type=int, default=0, help="arrêt après N analyses visibles (essais)")
    args = ap.parse_args()

    terrain = None
    if args.terrain:
        from .terrain import Terrain
        terrain = Terrain(args.terrain)
        print(f"Relief embarqué : {terrain.cols} x {terrain.rows} cellules")
    thermal = None
    if args.source == "mlx90640":
        from .sources import MLX90640Source
        thermal = MLX90640Source()
    elif args.source.startswith("udp:"):
        from .sources import UdpSource
        thermal = UdpSource(args.source.split(":", 1)[1])
    visible = detector = None
    if args.visible != "none":
        from .vision import FolderSource, Picamera2Source, YoloDetector
        visible = Picamera2Source() if args.visible == "picam" else FolderSource(args.visible.split(":", 1)[1])
        detector = YoloDetector(args.model, conf=args.conf)
        print(f"Vision : {args.visible}, modèle {args.model} ({detector.backend}), classes {detector.names}")
    fc = None if args.sans_autopilote else Autopilot(args.mavlink, args.baud, args.sysid)
    locate, dedup = Locator(fc, terrain), Dedup()
    fov_x, fov_y = (float(v) for v in args.fov.split("x"))
    cfx, cfy = (float(v) for v in args.cam_fov.split("x"))
    print(f"Code embarqué démarré : thermique {args.source}, visible {args.visible}, "
          f"autopilote {'aucun' if fc is None else args.mavlink}")

    def report(kind: str, text_fmt: str, pos, extra: str) -> None:
        lat, lon, dist = pos[:3]
        if dedup.new(kind, lat, lon):
            msg = text_fmt.format(lat=lat, lon=lon, dist=dist)
            if fc is not None:
                fc.alert(msg)
            print(f"{msg}  ({extra})")

    frames, analysed, last_visible = 0, 0, 0.0
    while True:
        if fc is not None:
            fc.poll()
        # --- caméra thermique : point chaud
        if thermal is not None:
            try:
                img, head = thermal.read()
            except Exception as exc:  # noqa: BLE001 — capteur momentanément illisible
                print(f"capteur thermique illisible : {exc}")
                time.sleep(0.5)
                img = None
            if img is not None:
                frames += 1
                hs = find_hotspot(img)
                if hs is not None:
                    pitch = float(head.get("pitch", args.pitch)) if head else args.pitch
                    pos = locate(hs["col"], hs["row"], img.shape[1], img.shape[0], fov_x, fov_y, pitch)
                    if pos is not None:
                        report("feu", "FEU {lat:.5f} {lon:.5f} " + f"{hs['temp_c']:.0f}C" + " d{dist:.0f}", pos,
                               f"thermique, image {frames}, fond {hs['background_c']} °C, {hs['pixels']} px chauds")
        elif visible is None:
            time.sleep(0.05)
        # --- caméra visible : YOLO feu / fumée
        if visible is not None and time.monotonic() - last_visible >= args.periode_visible:
            last_visible = time.monotonic()
            from .vision import aim_point
            rgb = visible.read()
            t0 = time.perf_counter()
            dets = detector.detect(rgb)
            ms = (time.perf_counter() - t0) * 1000
            analysed += 1
            name = f" [{visible.current.name}]" if getattr(visible, "current", None) else ""
            for cls in ("fumee", "feu"):
                best = max((d for d in dets if d["cls"] == cls), key=lambda d: d["conf"], default=None)
                if best is None:
                    continue
                tag = "FUMEE" if cls == "fumee" else "FEUV"
                cx, cy = aim_point(best)
                pos = locate(cx, cy, rgb.shape[1], rgb.shape[0], cfx, cfy, args.cam_pitch)
                if pos is None:
                    print(f"{tag} confiance {best['conf']:.2f} ({ms:.0f} ms) — non géolocalisé{name}")
                    continue
                report(cls + "_vis", tag + " {lat:.5f} {lon:.5f} " + f"c{best['conf']:.2f}" + " d{dist:.0f}", pos,
                       f"visible, {ms:.0f} ms{name}")
            if args.max_images and analysed >= args.max_images:
                return
            if thermal is None:
                time.sleep(max(0.0, args.periode_visible - (time.monotonic() - last_visible)))


if __name__ == "__main__":
    main()
