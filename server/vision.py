"""Analyses d'images (lot E) côté serveur.

Chaque image reçue de la simulation (Python ou Godot) porte, dans son en-tête :
    "det"   : détections du détecteur (seuil thermique ou détecteur simulé ; YOLO : "source")
    "truth" : vérité terrain (boîtes exactes des objets visibles) = annotations
Boîtes normalisées [x0, y0, x1, y1] (0..1, origine en haut à gauche).

Ce module :
  - prépare le message « vision » diffusé aux dashboards (boîtes sur la vidéo) ;
  - ARCHIVE automatiquement les images où une détection dépasse un seuil (au plus une image
    par drone et par classe toutes les N secondes simulées) : fichier + table `images` ;
  - enregistre, sur demande, un JEU DE DONNÉES au format YOLO (images/ + labels/ + data.yaml)
    pour entraîner le modèle du lot E2.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

CLASSES = ["personne", "personne_a_terre", "vehicule", "feu", "fumee"]


class VisionStore:
    def __init__(self) -> None:
        self.archive_threshold = 0.6
        self.archive_interval = 10.0
        self.last_archive: dict[tuple, float] = {}
        self.dataset_dir: Path | None = None
        self.dataset_count = 0
        self.dataset_every = 1          # 1 image sur N (les vignettes changent peu d'une image à l'autre)
        self.dataset_empty_keep = 1.0   # part des images SANS objet conservées (exemples négatifs)
        self._skip = 0

    def configure(self, cfg: dict) -> None:
        v = (cfg or {}).get("vision") or {}
        self.archive_threshold = float(v.get("archive_threshold", self.archive_threshold))
        self.archive_interval = float(v.get("archive_interval_s", self.archive_interval))

    def reset(self) -> None:
        self.last_archive.clear()

    # ------------------------------------------------------------------ diffusion

    @staticmethod
    def message(head: dict, run_id) -> dict:
        return {"type": "vision", "run_id": run_id, "drone": head.get("drone"), "t": head.get("t"),
                "w": head.get("w"), "h": head.get("h"), "mode": head.get("mode"), "focus": head.get("focus"),
                "source": head.get("source", "simulee"), "det": head.get("det") or [], "truth": head.get("truth") or [],
                "cam": head.get("cam")}                 # pose de la caméra : boîtes reportées sur la vue FPV

    # ------------------------------------------------------------------ archivage automatique

    def to_archive(self, head: dict) -> list[str]:
        """Classes justifiant l'archivage de cette image (vide : rien à archiver)."""
        t = float(head.get("t") or 0.0)
        drone = str(head.get("drone"))
        hits = []
        for d in head.get("det") or []:
            if d.get("fp") or float(d.get("conf", 0)) < self.archive_threshold:
                continue
            key = (drone, d.get("cls"))
            if t - self.last_archive.get(key, -1e9) >= self.archive_interval and d.get("cls") not in hits:
                hits.append(d.get("cls"))
        for c in hits:
            self.last_archive[(drone, c)] = t
        return hits

    # ------------------------------------------------------------------ jeu de données (YOLO)

    def dataset_start(self, root: Path, name: str, every: int = 1, empty_keep: float = 1.0) -> Path:
        d = root / name
        (d / "images").mkdir(parents=True, exist_ok=True)
        (d / "labels").mkdir(parents=True, exist_ok=True)
        (d / "data.yaml").write_text(
            "# Jeu de données synthétique généré par la simulation (vérité terrain)\n"
            f"path: {d.as_posix()}\ntrain: images\nval: images\n"
            f"names:\n" + "".join(f"  {i}: {c}\n" for i, c in enumerate(CLASSES)), encoding="utf-8")
        self.dataset_dir = d
        self.dataset_every = max(1, int(every))
        self.dataset_empty_keep = min(1.0, max(0.0, float(empty_keep)))
        self.dataset_count = len(list((d / "images").glob("*.jpg")))
        return d

    def dataset_stop(self) -> None:
        self.dataset_dir = None

    def dataset_add(self, head: dict, jpeg: bytes, run_id) -> None:
        if self.dataset_dir is None:
            return
        self._skip = (self._skip + 1) % self.dataset_every
        if self._skip:
            return
        if not head.get("truth") and random.random() > self.dataset_empty_keep:
            return
        stem = f"r{run_id or 0}_{head.get('drone')}_{float(head.get('t') or 0):08.2f}_{head.get('mode', 'visible')}"
        lines = []
        for b in head.get("truth") or []:
            if b.get("cls") not in CLASSES:
                continue
            x0, y0, x1, y1 = b["box"]
            w, h = x1 - x0, y1 - y0
            if w <= 0 or h <= 0:
                continue
            lines.append(f"{CLASSES.index(b['cls'])} {(x0 + x1) / 2:.5f} {(y0 + y1) / 2:.5f} {w:.5f} {h:.5f}")
        (self.dataset_dir / "images" / f"{stem}.jpg").write_bytes(jpeg)
        (self.dataset_dir / "labels" / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")
        # contexte de prise de vue (pour analyser les résultats par mode, altitude, nuit...)
        meta = {k: head.get(k) for k in ("drone", "t", "mode", "pitch", "x", "y", "z", "heading", "w", "h")}
        with (self.dataset_dir / "meta.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"image": f"{stem}.jpg", **meta}, ensure_ascii=False) + "\n")
        self.dataset_count += 1

    def dataset_status(self) -> dict:
        return {"recording": self.dataset_dir is not None, "dir": str(self.dataset_dir) if self.dataset_dir else None,
                "images": self.dataset_count, "every": self.dataset_every, "empty_keep": self.dataset_empty_keep,
                "classes": CLASSES}
