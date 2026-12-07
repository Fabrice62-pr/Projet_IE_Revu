"""Fausses alertes du seuil thermique et avis de YOLO, feu par feu, dans des simulations avec sources chaudes.

    python tools/eval_alertes.py [--modeles a.pt b.pt] [--simulations 12] [--minutes 120] [--processus 4]

Chaque simulation contient deux vrais départs de feu, des feux de camp, des barbecues, des bivouacs et des braises. Les
moyens au sol suivent les règles automatiques (aucune décision du PC) : YOLO ne fait qu'observer, et plusieurs modèles notent
exactement les mêmes images. Pour chaque feu confirmé par le seuil : vrai feu (cellule en feu à moins de 300 m) ou non, avis
de chaque modèle (sim/judge.py), surface chaude qui grandit, lieu (site de loisirs, zone brûlée).
Résultat : data/bilans_vision/alertes-<date>.json et tableau à l'écran. Graines différentes de celles des jeux de données.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HOURS = [11.5, 13.0, 18.5, 20.0]


def run_one(job: dict) -> list[dict]:
    import cv2
    import numpy as np
    from ultralytics import YOLO
    from server.analyzer import trained_size
    from sim.bridge import thermal_jpeg
    from sim.engine import Simulation, load_config
    from sim.judge import CLOSED, YoloJudge

    models = {Path(p).stem: (YOLO(p), trained_size(p)) for p in job["modeles"]}
    cfg = load_config()
    cfg.update(mavlink={}, compagnon=[], seed=job["graine"], scenario_events=[
        {"t": 600, "action": {"type": "ignite", "position": "random"}}, {"t": 3600, "action": {"type": "ignite", "position": "random"}}])
    cfg["clock"]["start_hour"] = HOURS[job["graine"] % len(HOURS)]
    cfg["civils"]["braconniers"]["actifs"] = False
    cfg["sources_chaudes"].update(actif=True, bivouacs_par_heure=job["bivouacs"])

    class Observer(YoloJudge):                       # note les images sans changer la simulation
        active = property(lambda self: True)

    class Multi:
        """Tient lieu de sim.judge : plusieurs observateurs, moyens au sol automatiques."""
        active, model = False, None

        def __init__(self, sim):
            self.sim = sim
            self.js = {k: Observer(sim) for k in models}
            self.late = []                           # réponses de YOLO : traitées après l'image, comme en direct

        def record(self, d, cam, ground, t):
            if not d.frame_info.get("det"):
                return
            img = None
            for k, j in self.js.items():
                n = len(j.frames.get(d.id, ()))
                last = j.frames[d.id][-1][0] if n else None
                j.record(d, cam, ground, t)
                if not j.frames.get(d.id) or j.frames[d.id][-1][0] == last:
                    continue
                if img is None:
                    img = cv2.imdecode(np.frombuffer(thermal_jpeg(d.frame), np.uint8), cv2.IMREAD_COLOR)
                m, size = models[k]
                r = m.predict(img, imgsz=size, conf=0.25, verbose=False)[0]
                det = []
                for box, c, conf in zip(r.boxes.xyxyn.tolist(), r.boxes.cls.tolist(), r.boxes.conf.tolist()):
                    if m.names[int(c)] == "feu":
                        det.append({"cls": "feu", "box": box, "conf": conf})
                self.late.append((j, d.id, round(t, 2), det))

        def step(self, dt, t):
            late, self.late = self.late, []
            for j, did, tt, det in late:
                j.on_result(did, tt, det)

        def state(self, inc):
            return {}

    cfg.setdefault("planification", {})["attendre_plan"] = False   # patrouilles automatiques, sans plan tracé
    with contextlib.redirect_stdout(io.StringIO()):
        s = Simulation(cfg)
    s.judge = Multi(s)
    out: dict[str, dict] = {}
    while s.t < job["minutes"] * 60:
        with contextlib.redirect_stdout(io.StringIO()):
            s.step()
        s.outbox.clear()
        for inc in s.fleet.incidents:
            if not inc["confirmed"] or "t_confirm" not in inc:
                continue
            o = out.get(inc["id"])
            if o is None:
                src = s.hot.near(inc["x"], inc["z"], 120.0)
                true = s.fire_near(inc["x"], inc["z"], 300.0)
                r, c = s.world.rc(inc["x"], inc["z"])
                burnt = bool((s.fire.state[max(r - 5, 0):r + 6, max(c - 5, 0):c + 6] == 3).any())
                out[inc["id"]] = o = {"graine": job["graine"], "incident": inc["id"], "t": s.t, "vrai_feu": true, "source": inc["source"],
                                      "cause": "feu" if true else src["kind"] if src else "braises" if burnt else "autre", "avis": {}}
            if inc["status"] in CLOSED:
                continue
            for k, j in s.judge.js.items():
                a = o["avis"].setdefault(k, {"verdict": None})
                op = j.opinion(inc)
                a.update(score=op["score"], images=op["images"], indices=op["indices"], croissance=j.growth(j.obs.get(inc["id"])))
                v = j.verdict(inc, s.t) if a["verdict"] is None else j._clear(op) if a["verdict"] != "confirme" else None
                if v and v != a["verdict"]:          # premier avis, puis avis précisé tant qu'il n'a pas confirmé
                    a.setdefault("premier", v)
                    a.update(verdict=v, delai_s=round(s.t - inc["t_confirm"]), score_verdict=op["score"], images_verdict=op["images"],
                             croissance_verdict=a["croissance"], indices_verdict=op["indices"])
    rep = s.bilan.report()["indicateurs"]
    return [dict(o, fausses_alertes_bilan=rep["fausses_alertes"]) for o in out.values()]


def table(rows: list[dict], models: list[str]) -> dict:
    real = [r for r in rows if r["vrai_feu"]]
    false = [r for r in rows if not r["vrai_feu"]]
    res = {"vrais_feux": len(real), "fausses_alertes": len(false), "causes": {}, "modeles": {}}
    for r in false:
        res["causes"][r["cause"]] = res["causes"].get(r["cause"], 0) + 1
    print(f"\nSeuil : {len(rows)} feux confirmés, dont {len(false)} fausses alertes {res['causes']}")
    for k in models:
        def verdicts(rs):
            out = {"confirme": 0, "non_confirme": 0, "sans_avis": 0, "sans": 0}
            for r in rs:
                out[(r["avis"].get(k) or {}).get("verdict") or "sans"] += 1
            return out
        a, b = verdicts(real), verdicts(false)
        res["modeles"][k] = {"vrais": a, "faux": b}
        print(f"  {k:<26} vrais feux : {a}   fausses alertes : {b}")
    return res


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    d = ROOT / "server" / "data" / "models"
    p.add_argument("--modeles", nargs="+", default=[str(d / "vision_thermique.pt")])
    p.add_argument("--simulations", type=int, default=12)
    p.add_argument("--minutes", type=float, default=120)
    p.add_argument("--bivouacs", type=float, default=2.0)
    p.add_argument("--processus", type=int, default=4)
    p.add_argument("--seed", type=int, default=201)
    p.add_argument("--sortie", type=Path, default=ROOT / "data" / "bilans_vision")
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    jobs = [{"graine": a.seed + k, "minutes": a.minutes, "modeles": a.modeles, "bivouacs": a.bivouacs} for k in range(a.simulations)]
    rows = []
    with mp.get_context("spawn").Pool(a.processus) as pool:
        for k, r in enumerate(pool.imap_unordered(run_one, jobs), 1):
            rows += r
            print(f"  {k}/{len(jobs)} simulations", flush=True)
    rows.sort(key=lambda r: (r["graine"], r["t"]))
    names = [Path(m).stem for m in a.modeles]
    res = table(rows, names)
    a.sortie.mkdir(parents=True, exist_ok=True)
    f = a.sortie / f"alertes-{time.strftime('%Y%m%d-%H%M')}.json"
    f.write_text(json.dumps({"reglages": {"simulations": a.simulations, "minutes": a.minutes, "bivouacs_par_heure": a.bivouacs,
                                          "modeles": names}, "synthese": res, "feux": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nEnregistré : {f}")


if __name__ == "__main__":
    main()
