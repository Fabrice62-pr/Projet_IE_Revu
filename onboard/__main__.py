"""Programme embarqué du drone (Raspberry Pi) : caméra thermique -> détection -> géolocalisation -> alerte.

    Sur le drone (Pixhawk relié au port série du Pi, MLX90640 en I2C) :
        python -m onboard --source mlx90640 --mavlink /dev/serial0 --baud 921600
    Avec la simulation (python -m sim, sections « mavlink » et « compagnon » de data/sim/config.json) :
        python -m onboard --source udp:0.0.0.0:5600 --mavlink udpin:0.0.0.0:14580 --sysid 3

Position, cap et hauteur au-dessus du terrain : télémétrie MAVLink de l'autopilote (GLOBAL_POSITION_INT,
ATTITUDE, TERRAIN_REPORT). Alerte : STATUSTEXT « FEU lat lon T°C » émis par le calculateur de bord
(composant 191) vers l'autopilote, qui la relaie au poste sol par la télémétrie (radio LoRa / SiK).
Une même zone n'est signalée qu'une fois toutes les 60 s (rayon 60 m).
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
        self.rel_alt = 0.0
        self.terrain_h = None
        self.heading = 0.0

    def poll(self) -> None:
        while True:
            try:
                m = self.conn.recv_match(blocking=False)
            except OSError:                           # liaison perdue (Windows : connexion réinitialisée) : on continue
                return
            if m is None:
                return
            if self.sysid and m.get_srcSystem() != self.sysid:
                continue
            t = m.get_type()
            if t == "GLOBAL_POSITION_INT":
                self.lat, self.lon = m.lat / 1e7, m.lon / 1e7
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


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m onboard", description=__doc__.split("\n")[0])
    ap.add_argument("--source", default="mlx90640", help="mlx90640 | udp:hôte:port")
    ap.add_argument("--mavlink", default="/dev/serial0", help="liaison autopilote (série ou udpin:...)")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--sysid", type=int, default=None, help="identifiant système de l'autopilote (lien partagé)")
    ap.add_argument("--pitch", type=float, default=-45.0, help="inclinaison de la caméra (°), si non fournie par la nacelle")
    ap.add_argument("--fov", default="55x35", help="champ de vision du MLX90640 (BAA : 55x35, BAB : 110x75)")
    args = ap.parse_args()

    if args.source == "mlx90640":
        from .sources import MLX90640Source
        src = MLX90640Source()
    else:
        from .sources import UdpSource
        src = UdpSource(args.source.split(":", 1)[1])
    fov_x, fov_y = (float(v) for v in args.fov.split("x"))
    fc = Autopilot(args.mavlink, args.baud, args.sysid)
    reported: list[tuple[float, float, float]] = []
    print(f"Code embarqué démarré : source {args.source}, autopilote {args.mavlink}")
    frames = 0
    while True:
        try:
            img, head = src.read()
        except Exception as exc:  # noqa: BLE001 — capteur momentanément illisible : on continue
            print(f"lecture du capteur impossible : {exc}")
            time.sleep(0.5)
            continue
        fc.poll()
        if img is None:
            continue
        frames += 1
        hs = find_hotspot(img)
        if hs is None or fc.lat is None:
            continue
        pitch = float(head.get("pitch", args.pitch)) if head else args.pitch
        pos = geolocate(fc.lat, fc.lon, fc.height_agl, fc.heading, pitch, hs["col"], hs["row"], img.shape[1], img.shape[0], fov_x, fov_y)
        if pos is None:
            continue
        lat, lon, dist = pos
        now = time.monotonic()
        reported[:] = [r for r in reported if now - r[2] < 60]
        if any(math.hypot((lat - a) * 110_900, (lon - b) * 92_000) < 60 for a, b, _ in reported):
            continue
        reported.append((lat, lon, now))
        msg = f"FEU {lat:.5f} {lon:.5f} {hs['temp_c']:.0f}C d{dist:.0f}"
        fc.alert(msg)
        print(f"[image {frames}] {msg} (fond {hs['background_c']} °C, {hs['pixels']} px chauds, hauteur sol {fc.height_agl:.0f} m)")


if __name__ == "__main__":
    main()
