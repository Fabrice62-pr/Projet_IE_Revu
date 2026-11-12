"""Vidéo des caméras embarquées.

Godot envoie chaque image sur le WebSocket /sim en trame BINAIRE :
    4 octets (longueur de l'en-tête, gros-boutiste) + en-tête JSON + image JPEG.
Le serveur garde la DERNIÈRE image de chaque drone (rien n'est enregistré, sauf capture) et
la diffuse aux navigateurs :
    /video/{drone}            flux MJPEG (multipart/x-mixed-replace), lu nativement par <img>
    /api/video/{drone}.jpg    dernière image (vignettes du mur vidéo)
Chaque flux MJPEG ouvert compte comme un « spectateur » : Godot en est informé
(video_config) et rend ce drone en grand format et à cadence élevée.
"""
from __future__ import annotations

import asyncio
import json
import struct
import time
from dataclasses import dataclass, field


@dataclass
class Frame:
    jpeg: bytes
    head: dict
    seq: int
    received: float = field(default_factory=time.time)


def parse_frame(data: bytes) -> Frame | None:
    if len(data) < 4:
        return None
    n = struct.unpack(">I", data[:4])[0]
    if n <= 0 or 4 + n > len(data):
        return None
    try:
        head = json.loads(data[4:4 + n].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(head, dict) or "drone" not in head:
        return None
    return Frame(jpeg=data[4 + n:], head=head, seq=0)


class VideoHub:
    def __init__(self) -> None:
        self.frames: dict[str, Frame] = {}
        self.viewers: dict[str, int] = {}
        self.seq = 0
        self.changed = asyncio.Condition()
        self.on_viewers_change = None    # rappel : la liste des drones regardés a changé

    def reset(self) -> None:
        self.frames.clear()

    async def push(self, f: Frame) -> None:
        self.seq += 1
        f.seq = self.seq
        self.frames[str(f.head["drone"])] = f
        async with self.changed:
            self.changed.notify_all()

    def focus(self) -> list[str]:
        return sorted(d for d, n in self.viewers.items() if n > 0)

    def _viewer(self, drone: str, delta: int) -> None:
        self.viewers[drone] = max(0, self.viewers.get(drone, 0) + delta)
        if self.on_viewers_change:
            self.on_viewers_change()

    async def mjpeg(self, drone: str):
        """Générateur du flux MJPEG d'un drone (tant que le navigateur le lit)."""
        self._viewer(drone, +1)
        last = -1
        try:
            while True:
                f = self.frames.get(drone)
                if f is None or f.seq == last:
                    async with self.changed:
                        try:
                            await asyncio.wait_for(self.changed.wait(), timeout=5.0)
                        except asyncio.TimeoutError:
                            pass
                    continue
                last = f.seq
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(f.jpeg)).encode() + b"\r\n\r\n" + f.jpeg + b"\r\n")
        finally:
            self._viewer(drone, -1)
