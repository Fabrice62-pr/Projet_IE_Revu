"""Service d'analyse YOLO (lot E2) : processus SÉPARÉ du serveur (le GPU ne ralentit jamais FastAPI).

    .venv\\Scripts\\python -m server.analyzer                       (modèle entraîné par défaut)
    .venv\\Scripts\\python -m server.analyzer --model yolo11s.pt    (YOLO COCO non adapté, pour comparer)

Il se connecte au serveur (WebSocket /analyzer), qui lui confie les images des caméras une par
une (la plus ancienne en attente, drones regardés d'abord) ; pour chacune il renvoie :
    {"type": "result", "drone", "t", "seq", "det": [{"cls", "conf", "box": [x0,y0,x1,y1]}], "ms"}
Le serveur diffuse ces boîtes au dashboard (source « yolo »), mesure en direct leur précision et
leur rappel face à la vérité terrain, et les transmet à la simulation (événements vision_* quand
data/config.json -> vision.events_source vaut « yolo » ou « both »).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

from .train_yolo import CLASSES, COCO_MAP, FIRE_MAP, MODELS_DIR
from .video import parse_frame


def load(model_path: str):
    from ultralytics import YOLO
    model = YOLO(model_path)
    names = [str(n) for n in model.names.values()]
    mapping = None if set(CLASSES) <= set(names) else {**COCO_MAP, **FIRE_MAP}   # modèle COCO ou feu/fumée : ramené à nos classes
    return model, mapping


def trained_size(model_path: str) -> int:
    """Taille d'image de l'entraînement (fichier .json voisin du modèle), 640 par défaut."""
    try:
        return int(json.loads(Path(model_path).with_suffix(".json").read_text(encoding="utf-8")).get("imgsz", 640))
    except (OSError, ValueError):
        return 640


async def run(url: str, model_path: str, imgsz: int, conf: float) -> None:
    import cv2
    import numpy as np
    model, mapping = load(model_path)
    name = Path(model_path).name
    model.predict(np.zeros((360, 640, 3), dtype=np.uint8), imgsz=imgsz, verbose=False)   # chauffe
    print(f"Modèle {name} chargé ({'classes du projet' if mapping is None else 'COCO ramené aux classes du projet'})")
    while True:
        try:
            async with websockets.connect(url, max_size=None) as ws:
                await ws.send(json.dumps({"type": "ready", "model": name, "classes": CLASSES}))
                print("Connecté au serveur :", url)
                n, t_stat = 0, time.time()
                async for msg in ws:
                    if isinstance(msg, str):
                        continue
                    f = parse_frame(msg)
                    if f is None:
                        await ws.send(json.dumps({"type": "result", "skip": True}))
                        continue
                    img = cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)
                    t0 = time.perf_counter()
                    r = model.predict(img, imgsz=imgsz, conf=conf, verbose=False)[0]
                    det = []
                    if r.boxes is not None and len(r.boxes):
                        for box, k, c in zip(r.boxes.xyxyn.tolist(), r.boxes.cls.tolist(), r.boxes.conf.tolist()):
                            label = model.names[int(k)]
                            cls = mapping.get(label) if mapping is not None else label
                            if cls in CLASSES:
                                det.append({"cls": cls, "conf": round(float(c), 3), "box": [round(v, 4) for v in box]})
                    ms = (time.perf_counter() - t0) * 1000
                    await ws.send(json.dumps({"type": "result", "drone": f.head.get("drone"), "t": f.head.get("t"),
                                              "seq": f.head.get("seq"), "det": det, "ms": round(ms, 1), "model": name}))
                    n += 1
                    if time.time() - t_stat >= 10:
                        print(f"{n / (time.time() - t_stat):5.1f} images/s analysées (dernière : {ms:.1f} ms)")
                        n, t_stat = 0, time.time()
        except (OSError, websockets.ConnectionClosed) as exc:
            print("Serveur injoignable, nouvel essai dans 3 s :", exc)
            await asyncio.sleep(3)


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m server.analyzer")
    # simulation d'Ifrane : images thermiques ; « vision_synthetique.pt » : ancienne simulation Godot (images visibles)
    default = next((p for p in (MODELS_DIR / "vision_thermique.pt", MODELS_DIR / "vision_synthetique.pt") if p.exists()), "yolo11s.pt")
    ap.add_argument("--model", default=str(default))
    ap.add_argument("--url", default="ws://127.0.0.1:8765/analyzer")
    ap.add_argument("--imgsz", type=int, default=0, help="0 : taille utilisée à l'entraînement")
    ap.add_argument("--conf", type=float, default=0.25)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(run(args.url, args.model, args.imgsz or trained_size(args.model), args.conf))


if __name__ == "__main__":
    main()
