"""Vision embarquée (caméra visible) : détection YOLO du feu et de la fumée.

Moteurs :
    ultralytics   modèle .pt / .onnx sur le processeur (PC, ou Raspberry Pi 5 sans accélérateur : prévoir
                  un petit modèle, ex. YOLO « n », 320 px)
    hailo         modèle compilé .hef sur l'accélérateur Hailo-8L (AI Kit du Raspberry Pi 5), via
                  picamera2.devices.Hailo (modèle YOLO compilé avec NMS intégré)
Sources :
    Picamera2Source   caméra du Raspberry Pi (Camera Module 3)
    FolderSource      dossier d'images (essais au sol, images de référence)

Classes reconnues : fire / flame / feu -> « feu », smoke / fumee -> « fumee » (les autres classes du
modèle sont rapportées telles quelles : personne, véhicule...).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

CLASS_MAP = {"fire": "feu", "flame": "feu", "feu": "feu", "smoke": "fumee", "fumee": "fumee"}


class YoloDetector:
    def __init__(self, model: str, conf: float = 0.35, imgsz: int = 640, labels: list[str] | None = None):
        self.conf = conf
        self.imgsz = imgsz
        self.backend = "hailo" if model.endswith(".hef") else "ultralytics"
        if self.backend == "hailo":
            from picamera2.devices import Hailo          # Raspberry Pi 5 + AI Kit uniquement
            self.hailo = Hailo(model)
            self.in_h, self.in_w, _ = self.hailo.get_input_shape()
            self.names = labels or ["fire", "smoke"]
        else:
            from ultralytics import YOLO
            self.model = YOLO(model)
            self.names = [self.model.names[i] for i in sorted(self.model.names)]

    def detect(self, rgb: np.ndarray) -> list[dict]:
        """Détections sur une image RGB (H, W, 3) : [{cls, conf, box (x0, y0, x1, y1) en pixels}]."""
        h, w = rgb.shape[:2]
        out = []
        if self.backend == "hailo":
            import cv2
            res = self.hailo.run(cv2.resize(rgb, (self.in_w, self.in_h)))
            for cid, dets in enumerate(res):              # par classe : [y0, x0, y1, x1, score] normalisés
                for d in dets:
                    if d[4] >= self.conf:
                        out.append({"cls": self._name(cid), "conf": float(d[4]),
                                    "box": (float(d[1]) * w, float(d[0]) * h, float(d[3]) * w, float(d[2]) * h)})
        else:
            r = self.model.predict(rgb[..., ::-1], conf=self.conf, imgsz=self.imgsz, verbose=False)[0]   # BGR attendu
            for b in r.boxes:
                x0, y0, x1, y1 = (float(v) for v in b.xyxy[0])
                out.append({"cls": self._name(int(b.cls)), "conf": float(b.conf), "box": (x0, y0, x1, y1)})
        return out

    def _name(self, cid: int) -> str:
        raw = self.names[cid] if cid < len(self.names) else str(cid)
        return CLASS_MAP.get(raw.lower(), raw)


def aim_point(det: dict) -> tuple[float, float]:
    """Pixel à géolocaliser : base du panache pour la fumée (le feu est dessous), centre sinon."""
    x0, y0, x1, y1 = det["box"]
    return (x0 + x1) / 2, (y1 if det["cls"] == "fumee" else (y0 + y1) / 2)


class Picamera2Source:
    def __init__(self, size=(1280, 720)):
        from picamera2 import Picamera2
        self.cam = Picamera2()
        self.cam.configure(self.cam.create_preview_configuration(main={"size": size, "format": "RGB888"}))
        self.cam.start()

    def read(self) -> np.ndarray:
        return self.cam.capture_array()[..., ::-1]       # RGB888 de libcamera = ordre BGR en mémoire


class FolderSource:
    """Images d'un dossier, en boucle (essais au sol, rejeu)."""

    def __init__(self, folder: str):
        self.files = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
        if not self.files:
            raise FileNotFoundError(f"aucune image dans {folder}")
        self.i = 0
        self.current = None

    def read(self) -> np.ndarray:
        from PIL import Image
        self.current = self.files[self.i % len(self.files)]
        self.i += 1
        return np.asarray(Image.open(self.current).convert("RGB"))
