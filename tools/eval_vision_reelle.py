"""Évaluation du détecteur embarqué (onboard/vision.py) sur des images RÉELLES annotées.

    python tools/eval_vision_reelle.py [modèle.pt]

Échantillon du jeu de test FireViewer v1 (Hugging Face) : FASDD (dont vues de drone, CC-BY-SA-4.0) et
Pyro-SDIS (caméras de vigie, Apache-2.0). Lecture partielle des fichiers Parquet (quelques groupes de
lignes, ~500 images, sans tout télécharger) : nécessite pyarrow et huggingface_hub.
Appariement prédiction / annotation : même classe et IoU >= 0,3 ; seuil de confiance 0,25.
"""
from __future__ import annotations

import collections
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402
from huggingface_hub import HfFileSystem  # noqa: E402
from PIL import Image  # noqa: E402

from onboard.vision import YoloDetector  # noqa: E402

BASE = "datasets/fireviewer/fire-smoke-detection-corpus-v1/data/test/"
PICKS = [("test-00000.parquet", [0, 20, 40]), ("test-00003.parquet", [0, 30])]


def norm(c: str) -> str:
    c = c.lower()
    return "fumee" if "smoke" in c else "feu" if ("fire" in c or "flame" in c) else c


def iou(a, b) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def main() -> None:
    model = sys.argv[1] if len(sys.argv) > 1 else "server/data/models/ref/feu_fumee_uav_yolo26m.pt"
    det = YoloDetector(model, conf=0.25)
    fs = HfFileSystem()
    tp, fn, fp = collections.Counter(), collections.Counter(), collections.Counter()
    neg_imgs = neg_alarm = n_img = 0
    sources = collections.Counter()
    for fname, groups in PICKS:
        pf = pq.ParquetFile(fs.open(BASE + fname, "rb", block_size=16 * 2**20))
        for g in groups:
            if g >= pf.num_row_groups:
                continue
            for r in pf.read_row_group(g, columns=["image", "source_name", "annotations_json"]).to_pylist():
                img = np.asarray(Image.open(io.BytesIO(r["image"]["bytes"])).convert("RGB"))
                n_img += 1
                sources[r["source_name"]] += 1
                gts = []
                for a in json.loads(r["annotations_json"] or "[]"):
                    x, y, w, h = a["bbox_xywh"]
                    gts.append((norm(a["class_name"]), (x, y, x + w, y + h)))
                preds = [d for d in det.detect(img) if d["cls"] in ("feu", "fumee")]
                if not gts:
                    neg_imgs += 1
                    neg_alarm += bool(preds)
                used: set[int] = set()
                for cls, gb in gts:
                    m = next((i for i, p in enumerate(preds) if i not in used and p["cls"] == cls and iou(p["box"], gb) >= 0.3), None)
                    if m is None:
                        fn[cls] += 1
                    else:
                        tp[cls] += 1
                        used.add(m)
                for i, p in enumerate(preds):
                    if i not in used:
                        fp[p["cls"]] += 1
    print(f"modèle {Path(model).name} | {n_img} images réelles {dict(sources)}")
    for c in ("fumee", "feu"):
        n = tp[c] + fn[c]
        if n or fp[c]:
            print(f"  {c:6} : rappel {tp[c]}/{n} = {tp[c] / max(n, 1):.0%} | précision {tp[c] / max(tp[c] + fp[c], 1):.0%} "
                  f"({fp[c]} fausses détections)")
    print(f"  images sans feu : {neg_imgs}, avec fausse alerte : {neg_alarm}")


if __name__ == "__main__":
    main()
