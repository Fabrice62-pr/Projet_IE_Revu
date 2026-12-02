"""Entraînement et évaluation du détecteur YOLO sur le jeu de données synthétique (lot E2).

    .venv\\Scripts\\python -m server.train_yolo --data server/data/dataset/synthetique
    .venv\\Scripts\\python -m server.train_yolo --data ... --eval-only    (évaluer sans entraîner)

Images thermiques d'Ifrane (tools/make_thermal_dataset.py) :
    .venv\\Scripts\\python -m server.train_yolo --data server/data/dataset/thermique --test server/data/dataset/thermique_vol --imgsz 320 --hsv 0

Étapes :
  1. Découpage apprentissage / validation PAR TRANCHES DE TEMPS de la simulation (deux images
     voisines se ressemblent trop : les séparer gonflerait artificiellement les scores).
  2. Références : modèles pré-entraînés NON adaptés, évalués sur la validation —
       YOLO COCO (person -> personne ; car, truck, bus, motorcycle -> vehicule),
       et, s'il est fourni (--fire-model), un modèle feu/fumée (fire -> feu, smoke -> fumee).
  3. Fine-tuning de YOLO (poids COCO au départ) sur nos 5 classes.
  4. Même évaluation pour le modèle entraîné : AP50 par classe (aire sous la courbe
     précision-rappel, appariement IoU >= 0,5), précision et rappel au seuil 0,25,
     et détail par mode de caméra (visible / thermique).
Résultats : server/data/models/vision_<nom>.pt (meilleurs poids) et vision_<nom>.json (scores).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import zlib
from collections import defaultdict
from pathlib import Path

CLASSES = ["personne", "personne_a_terre", "vehicule", "feu", "fumee"]
COCO_MAP = {"person": "personne", "car": "vehicule", "truck": "vehicule", "bus": "vehicule", "motorcycle": "vehicule"}
FIRE_MAP = {"fire": "feu", "flame": "feu", "smoke": "fumee"}
MODELS_DIR = Path(__file__).resolve().parent / "data" / "models"


# ---------------------------------------------------------------------- découpage

def split(data: Path, val_ratio: float = 0.2, block_s: float = 60.0) -> Path:
    """Écrit train.txt, val.txt et split.yaml. Les images sont groupées par tranches de temps
    (block_s secondes simulées) ; des tranches tirées au hasard (graine fixe) forment la
    validation jusqu'à atteindre ~val_ratio des images."""
    meta = {}
    mf = data / "meta.jsonl"
    if mf.exists():
        for line in mf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                m = json.loads(line)
                meta[m["image"]] = m
    blocks: dict[str, list[str]] = defaultdict(list)
    for img in sorted((data / "images").glob("*.jpg")):
        m = meta.get(img.name, {})
        run = img.name.split("_")[0]
        blocks[f"{run}:{int(float(m.get('t') or 0) // block_s)}"].append(img.resolve().as_posix())
    order = sorted(blocks, key=lambda b: zlib.crc32(b.encode()))   # ordre pseudo-aléatoire reproductible
    total = sum(len(v) for v in blocks.values())
    train, val = [], []
    for b in order:
        (val if len(val) < val_ratio * total else train).extend(blocks[b])
    (data / "train.txt").write_text("\n".join(train), encoding="utf-8")
    (data / "val.txt").write_text("\n".join(val), encoding="utf-8")
    y = data / "split.yaml"
    y.write_text(f"path: {data.resolve().as_posix()}\ntrain: train.txt\nval: val.txt\nnames:\n"
                 + "".join(f"  {i}: {c}\n" for i, c in enumerate(CLASSES)), encoding="utf-8")
    print(f"Découpage : {len(train)} images d'apprentissage, {len(val)} de validation (tranches de {block_s:.0f} s)")
    return y


def read_labels(img: Path) -> list[tuple[str, list[float]]]:
    lab = img.parent.parent / "labels" / (img.stem + ".txt")
    out = []
    if lab.exists():
        for line in lab.read_text(encoding="utf-8").splitlines():
            p = line.split()
            if len(p) == 5:
                c, x, y, w, h = int(p[0]), *map(float, p[1:])
                out.append((CLASSES[c], [x - w / 2, y - h / 2, x + w / 2, y + h / 2]))
    return out


def class_counts(paths: list[Path]) -> dict:
    n = defaultdict(int)
    for p in paths:
        for c, _ in read_labels(p):
            n[c] += 1
    return {c: n[c] for c in CLASSES}


# ---------------------------------------------------------------------- évaluation

def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def evaluate(preds: dict, gts: dict, thr_iou: float = 0.5, thr_conf: float = 0.25) -> dict:
    """preds/gts : image -> [(classe, [x0,y0,x1,y1], conf)] / [(classe, box)]. AP50 par classe (toutes
    les valeurs de rappel), précision et rappel au seuil de confiance thr_conf."""
    res = {}
    for c in CLASSES:
        n_gt = sum(1 for g in gts.values() for k, _ in g if k == c)
        dets = sorted(((conf, img, box) for img, ps in preds.items() for k, box, conf in ps if k == c), reverse=True)
        used = defaultdict(set)
        tp, fp = [], []
        for conf, img, box in dets:
            best, bi = 0.0, -1
            for i, (k, g) in enumerate(gts.get(img, [])):
                if k == c and i not in used[img]:
                    v = iou(box, g)
                    if v > best:
                        best, bi = v, i
            if best >= thr_iou:
                used[img].add(bi)
                tp.append(1), fp.append(0)
            else:
                tp.append(0), fp.append(1)
        ap, prec_at, rec_at = 0.0, None, None
        if n_gt and dets:
            ctp = cfp = 0
            precs, recs = [], []
            for (conf, _, _), t_, f_ in zip(dets, tp, fp):
                ctp += t_
                cfp += f_
                precs.append(ctp / (ctp + cfp))
                recs.append(ctp / n_gt)
                if conf >= thr_conf:
                    prec_at, rec_at = precs[-1], recs[-1]
            # précision interpolée (enveloppe décroissante), aire sous la courbe
            for i in range(len(precs) - 2, -1, -1):
                precs[i] = max(precs[i], precs[i + 1])
            prev_r = 0.0
            for p_, r_ in zip(precs, recs):
                ap += p_ * (r_ - prev_r)
                prev_r = r_
        res[c] = {"ap50": round(ap, 4), "precision": None if prec_at is None else round(prec_at, 3),
                  "recall": 0.0 if rec_at is None else round(rec_at, 3), "objects": n_gt, "detections": len(dets)}
    present = [r["ap50"] for r in res.values() if r["objects"]]
    res["mAP50"] = round(sum(present) / len(present), 4) if present else 0.0
    return res


def predict(model, images: list[Path], mapping: dict | None, imgsz: int) -> dict:
    """Prédictions d'un modèle Ultralytics, ramenées à nos classes (mapping : nom du modèle -> nos classes)."""
    names = model.names
    out = {}
    for i in range(0, len(images), 32):
        batch = images[i:i + 32]
        for img, r in zip(batch, model.predict([str(p) for p in batch], imgsz=imgsz, conf=0.01, verbose=False)):
            dets = []
            if r.boxes is not None and len(r.boxes):
                xyxyn = r.boxes.xyxyn.tolist()
                for box, k, conf in zip(xyxyn, r.boxes.cls.tolist(), r.boxes.conf.tolist()):
                    name = names[int(k)]
                    c = mapping.get(name) if mapping is not None else name
                    if c in CLASSES:
                        dets.append((c, box, float(conf)))
            out[img.name] = dets
    return out


def read_meta(data: Path) -> dict:
    f = data / "meta.jsonl"
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    return {m["image"]: m for m in (json.loads(x) for x in lines if x.strip())}


def threshold(images: list[Path], meta: dict, gts: dict) -> dict | None:
    """Scores du détecteur à seuil, si ses boîtes ont été enregistrées avec les images."""
    if not any("det" in meta.get(p.name, {}) for p in images):
        return None
    return evaluate({p.name: [(b["cls"], b["box"], b["conf"]) for b in meta.get(p.name, {}).get("det", [])] for p in images}, gts)


def show(title: str, res: dict) -> None:
    print(f"\n{title} — mAP50 {res['mAP50']:.3f}")
    for c in CLASSES:
        r = res[c]
        if r["objects"]:
            p = "-" if r["precision"] is None else f"{r['precision']:.0%}"
            print(f"  {c:<17} AP50 {r['ap50']:.3f}   précision {p:>5}   rappel {r['recall']:.0%}   ({r['objects']} objets)")


def by_mode(preds: dict, gts: dict, meta: dict) -> dict:
    out = {}
    for mode in ("visible", "thermique"):
        keep = {k for k in gts if meta.get(k, {}).get("mode") == mode}
        if keep:
            out[mode] = evaluate({k: v for k, v in preds.items() if k in keep}, {k: v for k, v in gts.items() if k in keep})
    return out


# ---------------------------------------------------------------------- programme

def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m server.train_yolo")
    ap.add_argument("--data", type=Path, required=True, help="dossier du jeu de données (images/, labels/, meta.jsonl)")
    ap.add_argument("--model", default="yolo11s.pt", help="poids de départ (COCO)")
    ap.add_argument("--fire-model", default="", help="poids d'un modèle feu/fumée pré-entraîné (référence)")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--name", default="")
    ap.add_argument("--hsv", type=float, default=1.0, help="force des variations de couleur (0 : palette thermique inchangée)")
    ap.add_argument("--test", type=Path, action="append", default=[], help="autre jeu de données, jamais vu à l'entraînement")
    ap.add_argument("--eval-only", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from ultralytics import YOLO

    data = args.data.resolve()
    name = args.name or data.name
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    yaml = split(data)
    val = [Path(p) for p in (data / "val.txt").read_text(encoding="utf-8").split("\n") if p]
    train = [Path(p) for p in (data / "train.txt").read_text(encoding="utf-8").split("\n") if p]
    meta = read_meta(data)
    gts = {p.name: read_labels(p) for p in val}
    report = {"dataset": data.name, "imgsz": args.imgsz, "train_images": len(train), "val_images": len(val),
              "train_objects": class_counts(train), "val_objects": class_counts(val), "results": {}}
    print("Objets (apprentissage) :", report["train_objects"])
    print("Objets (validation)    :", report["val_objects"])

    # --- références : modèles pré-entraînés non adaptés
    base = YOLO(args.model)
    r = evaluate(predict(base, val, COCO_MAP, args.imgsz), gts)
    show(f"Référence : {args.model} (COCO, sans adaptation)", r)
    report["results"]["coco_pretrained"] = r
    r = threshold(val, meta, gts)
    if r:
        show("Référence : détecteur à seuil (embarqué)", r)
        report["results"]["seuil"] = r
    if args.fire_model:
        fm = YOLO(args.fire_model)
        mapping = {n: FIRE_MAP[k] for n in fm.names.values() for k in FIRE_MAP if k in str(n).lower()}
        r = evaluate(predict(fm, val, mapping, args.imgsz), gts)
        show(f"Référence : {Path(args.fire_model).name} (feu/fumée, sans adaptation)", r)
        report["results"]["fire_pretrained"] = r

    # --- fine-tuning
    best = MODELS_DIR / f"vision_{name}.pt"
    if not args.eval_only:
        t0 = time.time()
        model = YOLO(args.model)
        model.train(data=str(yaml), epochs=args.epochs, imgsz=args.imgsz, batch=args.batch, device=0, workers=2,
                    project=str(MODELS_DIR / "runs"), name=name, exist_ok=True, patience=15, cos_lr=True,
                    plots=True, verbose=False, hsv_h=0.015 * args.hsv, hsv_s=0.7 * args.hsv, hsv_v=0.4 * args.hsv)
        trained = MODELS_DIR / "runs" / name / "weights" / "best.pt"
        shutil.copy2(trained, best)
        report["train_minutes"] = round((time.time() - t0) / 60, 1)
        print(f"\nEntraînement terminé en {report['train_minutes']} min -> {best}")
    if best.exists():
        tuned = YOLO(str(best))
        preds = predict(tuned, val, None, args.imgsz)
        r = evaluate(preds, gts)
        show(f"Modèle entraîné : {best.name}", r)
        report["results"]["finetuned"] = r
        report["results"]["finetuned_by_mode"] = by_mode(preds, gts, meta)
        for mode, rm in report["results"]["finetuned_by_mode"].items():
            show(f"   … images {mode}", rm)
        for td in args.test:                    # jeux de test indépendants
            td = td.resolve()
            imgs = sorted((td / "images").glob("*.jpg"))
            g = {p.name: read_labels(p) for p in imgs}
            res = {"images": len(imgs), "finetuned": evaluate(predict(tuned, imgs, None, args.imgsz), g)}
            show(f"Test « {td.name} » ({len(imgs)} images) : {best.name}", res["finetuned"])
            s = threshold(imgs, read_meta(td), g)
            if s:
                res["seuil"] = s
                show(f"Test « {td.name} » : détecteur à seuil", s)
            report["results"].setdefault("test", {})[td.name] = res
    out = MODELS_DIR / f"vision_{name}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nScores enregistrés : {out}")


if __name__ == "__main__":
    main()
