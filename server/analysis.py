"""Lien avec le service d'analyse YOLO (server/analyzer.py) — lot E2.

Le serveur confie au service les images des caméras UNE PAR UNE (modèle « tirer » : il en
réclame une nouvelle dès qu'il a fini la précédente), en privilégiant les drones regardés dans
le dashboard, puis la plus ancienne en attente. Pour chaque résultat :
  - les boîtes sont diffusées au dashboard (message « vision », source « yolo ») ;
  - elles sont comparées à la vérité terrain de la même image (appariement IoU >= 0,3) :
    précision et rappel par classe sur les 300 dernières images (message « yolo_metrics ») ;
  - elles sont transmises à la simulation, qui les géolocalise et produit les événements
    vision_* si data/config.json -> vision.events_source vaut « yolo » ou « both ».
"""
from __future__ import annotations

import asyncio
import json
import struct
import time
from collections import deque

from .video import Frame

CLASSES = ["personne", "personne_a_terre", "vehicule", "feu", "fumee"]


def pack(head: dict, jpeg: bytes) -> bytes:
    h = json.dumps(head, ensure_ascii=False).encode("utf-8")
    return struct.pack(">I", len(h)) + h + jpeg


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def match(det: list, truth: list, thr: float = 0.3) -> dict:
    """Compte par classe : vrais positifs, fausses alertes, objets manqués (une image)."""
    out = {c: [0, 0, 0] for c in CLASSES}
    used = set()
    for d in sorted(det, key=lambda x: -x.get("conf", 0)):
        best, bi = 0.0, -1
        for i, g in enumerate(truth):
            if g["cls"] == d["cls"] and i not in used:
                v = _iou(d["box"], g["box"])
                if v > best:
                    best, bi = v, i
        if d["cls"] not in out:
            continue
        if best >= thr:
            used.add(bi)
            out[d["cls"]][0] += 1
        else:
            out[d["cls"]][1] += 1
    for i, g in enumerate(truth):
        if i not in used and g["cls"] in out:
            out[g["cls"]][2] += 1
    return out


class AnalyzerLink:
    def __init__(self) -> None:
        self.ws = None
        self.model: str | None = None
        self.pending: dict[str, Frame] = {}
        self.wake = asyncio.Event()
        self.window: deque = deque(maxlen=300)
        self.done: deque = deque(maxlen=200)      # instants des analyses (cadence)
        self.ms: deque = deque(maxlen=50)
        self.last_metrics = 0.0

    def offer(self, frame: Frame) -> None:
        if self.ws is not None:
            self.pending[str(frame.head.get("drone"))] = frame
            self.wake.set()

    async def next_frame(self, focus: list[str]) -> Frame:
        while not self.pending:
            self.wake.clear()
            await self.wake.wait()
        drone = min(self.pending, key=lambda d: (d not in focus, self.pending[d].received))
        return self.pending.pop(drone)

    def record(self, det: list, truth: list, ms: float) -> None:
        self.window.append(match(det, truth))
        self.done.append(time.time())
        self.ms.append(ms)

    def metrics(self) -> dict:
        tot = {c: [0, 0, 0] for c in CLASSES}
        for m in self.window:
            for c, v in m.items():
                for i in range(3):
                    tot[c][i] += v[i]
        cls = {}
        for c, (tp, fp, fn) in tot.items():
            if tp + fp + fn:
                cls[c] = {"precision": round(tp / (tp + fp), 3) if tp + fp else None,
                          "recall": round(tp / (tp + fn), 3) if tp + fn else None, "tp": tp, "fp": fp, "fn": fn}
        span = (self.done[-1] - self.done[0]) if len(self.done) > 1 else 0
        return {"type": "yolo_metrics", "model": self.model, "frames": len(self.window),
                "fps": round((len(self.done) - 1) / span, 1) if span > 0 else 0.0,
                "ms": round(sum(self.ms) / len(self.ms), 1) if self.ms else None, "classes": cls}
