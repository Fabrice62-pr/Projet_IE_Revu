"""Jeu de données YOLO d'images thermiques simulées (MLX90640), annoté par la vérité terrain de la simulation.

    python tools/make_thermal_dataset.py                       -> server/data/dataset/thermique (apprentissage, validation)
    python tools/make_thermal_dataset.py --vol                 -> server/data/dataset/thermique_vol (images prises en vol)

« thermique » : scènes tirées au hasard (lieu, heure, météo, âge du feu, scènes sans feu, sources
chaudes trompeuses : feux de camp, barbecues, braises) vues sous des poses proches de
celles des drones. « thermique_vol » : simulations complètes, images telles que la flotte les prend (test indépendant).
Les images passent par le même rendu que celles envoyées au poste de commandement (sim/bridge.py).
Dossier : images/, labels/ (format YOLO), data.yaml, meta.jsonl (contexte et boîtes du détecteur à seuil, pour comparer).
Entraînement : python -m server.train_yolo --data server/data/dataset/thermique --test server/data/dataset/thermique_vol
               --imgsz 320 --hsv 0
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import random
import shutil
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.vision import CLASSES  # noqa: E402
from sim.bridge import thermal_jpeg  # noqa: E402
from sim.drones.sensors import ThermalCamera  # noqa: E402
from sim.engine import Simulation, load_config  # noqa: E402
from sim.world.fire import Fire  # noqa: E402
from sim.world.hotspots import KINDS  # noqa: E402
from sim.world.weather import Weather  # noqa: E402
from sim.world.worldpack import World  # noqa: E402

OUT = ROOT / "server" / "data" / "dataset"
POSES = [(120, -35), (80, -45), (60, -90), (80, -30), (100, -60)]     # hauteur sol (m), inclinaison (°) : rôles et réglages opérateur


class Writer:
    def __init__(self, name: str):
        self.dir = OUT / name
        if self.dir.exists():
            shutil.rmtree(self.dir)
        (self.dir / "images").mkdir(parents=True)
        (self.dir / "labels").mkdir()
        (self.dir / "data.yaml").write_text(
            "# Images thermiques simulées, annotées par la vérité terrain (tools/make_thermal_dataset.py)\n"
            f"path: {self.dir.as_posix()}\ntrain: images\nval: images\nnames:\n"
            + "".join(f"  {i}: {c}\n" for i, c in enumerate(CLASSES)), encoding="utf-8")
        self.meta = (self.dir / "meta.jsonl").open("w", encoding="utf-8")
        self.n = self.fire = self.boxes = 0

    def add(self, stem: str, img, truth: list, det: list, **ctx) -> None:
        lines = []
        for b in truth:
            x0, y0, x1, y1 = b["box"]
            lines.append(f"{CLASSES.index(b['cls'])} {(x0 + x1) / 2:.5f} {(y0 + y1) / 2:.5f} {x1 - x0:.5f} {y1 - y0:.5f}")
        (self.dir / "images" / f"{stem}.jpg").write_bytes(thermal_jpeg(img))
        (self.dir / "labels" / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")
        self.meta.write(json.dumps({"image": f"{stem}.jpg", "mode": "thermique", "det": det, "tmax": round(float(img.max()), 1), **ctx},
                                   ensure_ascii=False) + "\n")
        self.n += 1
        self.fire += bool(truth)
        self.boxes += len(truth)

    def close(self) -> None:
        self.meta.close()
        print(f"{self.dir} : {self.n} images, dont {self.fire} avec feu ({self.boxes} boîtes)")


def camera() -> ThermalCamera:
    spec = json.loads((ROOT / "data" / "drones" / "eclaireur.json").read_text(encoding="utf-8"))
    return ThermalCamera(next(c for c in spec["capteurs"] if c["type"] == "thermique"))


def scenes(n: int, per: int, seed: int) -> None:
    cfg = load_config()
    w = World(cfg.get("zone", "ifrane"))
    cam, out, rng = camera(), Writer("thermique"), np.random.default_rng(seed)
    land = np.argwhere(w.fuel > 0)
    for k in range(n):
        wcfg = dict(cfg["weather"], wind_speed=float(rng.uniform(1, 11)), wind_dir_deg=float(rng.uniform(0, 360)),
                    temp_min=float(rng.uniform(5, 18)), days_since_rain=float(rng.uniform(5, 40)))
        wcfg["temp_max"] = wcfg["temp_min"] + float(rng.uniform(8, 22))
        clock = dict(cfg["clock"], start_hour=float(rng.uniform(0, 24)))
        weather = Weather(wcfg, clock, w.frame.lat0, w.frame.lon0, random.Random(int(rng.integers(1 << 30))))
        fire = Fire(w, cfg["fire"], np.random.default_rng(int(rng.integers(1 << 30))))
        if rng.random() < 0.8:
            for _ in range(int(rng.choice([1, 1, 1, 2, 3]))):            # foyer unique ou foyers voisins
                r, c = land[rng.integers(len(land))] if fire.burning_count == 0 else np.argwhere(fire.state == 2)[0] + rng.integers(-12, 13, 2)
                fire.ignite_cell(int(np.clip(r, 0, w.rows - 1)), int(np.clip(c, 0, w.cols - 1)))
            age = math.exp(rng.uniform(math.log(10), math.log(3600)))
            for _ in range(int(age / 2)):
                fire.step(2.0, weather)
        burning = np.argwhere(fire.state == 2)
        if len(burning) and rng.random() < 0.35:                          # feu vieilli ou éteint : braises
            for r, c in burning[rng.random(len(burning)) < rng.uniform(0.3, 1.0)]:
                fire.extinguish(int(r), int(c), 1200.0 * (rng.random() < 0.6))
            for _ in range(int(rng.uniform(0, 1800) / 2)):
                fire.step(2.0, weather)
            burning = np.argwhere(fire.state == 2)
        burnt = np.argwhere(fire.state == 3)
        hot = np.zeros((0, 4))
        if rng.random() < 0.6:                                            # sources chaudes : seules, groupées, ou près du feu
            near = burning if len(burning) and rng.random() < 0.3 else land
            r, c = near[rng.integers(len(near))]
            cx, cz = w.cell_center(int(r), int(c))
            hot = np.array([(cx + rng.normal(0, 60), cz + rng.normal(0, 60), KINDS[q][0] * rng.uniform(0.5, 1.6), KINDS[q][1] * rng.uniform(0.85, 1.1))
                            for q in rng.choice(list(KINDS), int(rng.integers(1, 5)))])
        for j in range(per):
            agl, pitch = POSES[rng.integers(len(POSES))]
            agl *= float(rng.uniform(0.6, 1.4))
            pitch = float(np.clip(pitch + rng.uniform(-8, 8), -90, -15))
            u = rng.random()
            if len(hot) and u < (0.35 if len(burning) else 0.75):         # source chaude dans le champ
                tx, tz = hot[rng.integers(len(hot)), :2]
            else:
                if len(burning) and u < 0.85:                             # feu dans le champ, ou tout près du bord
                    r, c = burning[rng.integers(len(burning))]
                elif len(burnt) and u < 0.92:
                    r, c = burnt[rng.integers(len(burnt))]
                else:
                    r, c = land[rng.integers(len(land))]
                tx, tz = w.cell_center(int(r), int(c))
            yaw = float(rng.uniform(-180, 180))
            look = math.radians(-float(np.clip(pitch + rng.uniform(-16, 16), -90, -8)))
            d = min(1500.0, agl / math.tan(look)) if look < math.radians(89) else 0.0
            a = math.radians(yaw + rng.uniform(-28, 28))
            x, z = tx - math.cos(a) * d, tz - math.sin(a) * d
            if not (w.x0 + 100 < x < w.x1 - 100 and w.z0 + 100 < z < w.z1 - 100):
                continue
            y = w.height_at(x, z) + agl
            img, ground, _ = cam.render(w, fire.state, weather, (x, y, z), yaw, pitch, rng, hot, fire)
            # un identifiant de scène par « run » et un instant fixe : le découpage ne sépare jamais une scène en deux
            out.add(f"s{k:04d}_{j:03d}", img, cam.truth(w, fire.state, ground), cam.boxes(img), t=0.0, drone="scene",
                    x=round(x, 1), y=round(y, 1), z=round(z, 1), pitch=round(pitch, 1), heading=round(yaw, 1),
                    hour=round(weather.hour, 1), cells=int(len(burning)), sources=int(len(hot)))
        if k % 20 == 19:
            print(f"  scène {k + 1}/{n} : {out.n} images")
    out.close()


def flights(n: int, minutes: float, seed: int) -> None:
    out = Writer("thermique_vol")
    for k in range(n):
        cfg = load_config()
        rng = np.random.default_rng(seed + k)
        cfg.update(mavlink={}, compagnon=[], seed=seed + k, scenario_events=[
            {"t": 300, "action": {"type": "ignite", "position": "random"}}, {"t": 1500, "action": {"type": "ignite", "position": "random"}}])
        cfg["clock"]["start_hour"] = float(rng.choice([2, 7, 11, 13, 16, 19, 22]))
        cfg["civils"]["braconniers"]["actifs"] = False
        cfg["sources_chaudes"].update(actif=True, bivouacs_par_heure=2.0)
        cfg.setdefault("planification", {})["attendre_plan"] = False   # patrouilles automatiques, sans plan tracé
        with contextlib.redirect_stdout(io.StringIO()):
            s = Simulation(cfg)
        last = {}
        while s.t < minutes * 60:
            with contextlib.redirect_stdout(io.StringIO()):
                s.step()
            s.outbox.clear()
            if int(s.t / s.dt) % 60:                                      # toutes les 30 s
                continue
            for d in s.fleet.drones:
                if d.frame is None or not d.flying or last.get(d.id) == d.frame_t:
                    continue
                last[d.id] = d.frame_t
                i = d.frame_info
                if not i["truth"] and not i["det"] and rng.random() > 0.35:   # beaucoup d'images de patrouille sans rien
                    continue
                out.add(f"v{k:02d}_{d.id}_{d.frame_t:07.1f}", d.frame, i["truth"], i["det"], t=d.frame_t, drone=d.id, hour=round(s.weather.hour, 1))
        print(f"  simulation {k + 1}/{n} : {out.n} images")
    out.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--scenes", type=int, default=420)
    p.add_argument("--par-scene", type=int, default=26)
    p.add_argument("--vol", action="store_true", help="images prises en vol (test), au lieu des scènes")
    p.add_argument("--simulations", type=int, default=8)
    p.add_argument("--minutes", type=float, default=60)
    p.add_argument("--seed", type=int, default=7001)
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if a.vol:
        flights(a.simulations, a.minutes, a.seed + 100_000)
    else:
        scenes(a.scenes, a.par_scene, a.seed)


if __name__ == "__main__":
    main()
