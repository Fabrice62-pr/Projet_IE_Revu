"""Génération d'un jeu de données synthétique (lot E2) en pilotant la simulation.

    .venv\\Scripts\\python -m server.dataset_director --minutes 30 --name synthetique

Prérequis : serveur lancé (python -m server) et Godot lancé EN FENÊTRE (le mode sans affichage
ne rend pas d'image). Le directeur, comme un opérateur du dashboard :
  - envoie à tour de rôle quelques drones au-dessus de sujets variés (parcs et visiteurs,
    véhicules, feux, blessés, lisières, forêt, ville) à des altitudes, angles de nacelle et modes
    (auto / visible / thermique) tirés au hasard, et regarde leur caméra (grand format) ;
  - provoque régulièrement des situations : départs de feu, braconniers, blessés, pluie ;
  - laisse le temps compressé faire alterner le jour et la nuit ;
  - enregistre les images avec leurs annotations exactes (format YOLO) dans
    server/data/dataset/<nom>/ (POST /api/dataset).
À la fin, les drones sont rendus à l'orchestrateur.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
import threading
import time
import urllib.request

import websockets

BASE = "http://127.0.0.1:8765"
WS = "ws://127.0.0.1:8765/dashboard"


def get(path: str):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def post(path: str, body: dict):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


class Viewer(threading.Thread):
    """Lit le flux MJPEG d'un drone : le serveur le considère « regardé » (grand format, 8 img/s)."""

    def __init__(self, drone: str):
        super().__init__(daemon=True)
        self.drone = drone
        self.stop = False

    def run(self):
        try:
            with urllib.request.urlopen(f"{BASE}/video/{self.drone}", timeout=30) as r:
                while not self.stop:
                    if not r.read1(65536):
                        break
        except Exception:  # noqa: BLE001 — drone indisponible, flux coupé
            pass


class Director:
    def __init__(self, ws, meta: dict, rng: random.Random):
        self.ws = ws
        self.meta = meta
        self.rng = rng
        self.viewers: dict[str, Viewer] = {}
        self.parks = [z for pl in meta["places"] if pl["kind"] == "park" for z in pl["zones"]]
        fr = meta["forest_rect"]
        self.forest = (fr[0], fr[1], fr[0] + fr[2], fr[1] + fr[3])
        cr = meta["city_rect"]
        self.city = (cr[0], cr[1], cr[0] + cr[2], cr[1] + cr[3])

    async def cmd(self, action: dict) -> None:
        await self.ws.send(json.dumps({"type": "command", "action": action}))

    # ------------------------------------------------------------------ sujets à filmer

    def subject(self, live: dict):
        r = self.rng.random()
        units = [u for u in live.get("units", []) if u["kind"] != "drone"]
        cas = [c for c in live.get("casualties", []) if c.get("status") in ("au_sol", "secours_en_route", "soins")]
        w = live.get("world", {})
        people = live.get("people", [])
        if r < 0.22 and self.parks:
            z = self.rng.choice(self.parks)
            return "parc", z["center"][0] + self.rng.uniform(-20, 20), z["center"][1] + self.rng.uniform(-20, 20)
        if r < 0.40 and w.get("fire_active"):
            fp = w.get("fire_position") or [0, 0, 0]
            return "feu", fp[0] + self.rng.uniform(-30, 30), fp[2] + self.rng.uniform(-30, 30)
        if r < 0.60 and units:
            u = self.rng.choice(units)
            return "vehicule " + u["id"], u["x"], u["z"]
        if r < 0.70 and cas:
            c = self.rng.choice(cas)
            return "blesse " + c["victim_id"], c["position"][0], c["position"][2]
        if r < 0.80 and people:
            p = self.rng.choice(people)
            return "personne", p[0], p[1]
        if r < 0.88:
            return "ville", self.rng.uniform(self.city[0], self.city[2]), self.rng.uniform(self.city[1], self.city[3])
        return "foret", self.rng.uniform(self.forest[0], self.forest[2]), self.rng.uniform(self.forest[1], self.forest[3])

    async def shoot(self, drone: dict, live: dict) -> str:
        """Place le drone pour que le sujet soit dans le champ de sa caméra."""
        what, tx, tz = self.subject(live)
        alt = self.rng.choice([15, 20, 25, 30, 40, 50, 65])
        pitch = self.rng.choices(["oblique", "avant", "verticale"], [0.5, 0.2, 0.3])[0]
        mode = self.rng.choices(["auto", "visible", "thermique"], [0.65, 0.15, 0.2])[0]
        # en oblique le sol filmé est ~alt mètres devant le drone : on se place en retrait,
        # dans l'axe d'arrivée (le drone fait face à sa direction de vol)
        dx, dz = tx - drone["x"], tz - drone["z"]
        d = math.hypot(dx, dz) or 1.0
        back = {"oblique": alt * 0.9, "avant": alt * 3.0, "verticale": 0.0}[pitch]
        gx, gz = tx - dx / d * back, tz - dz / d * back
        gx, gz = max(-580.0, min(580.0, gx)), max(-580.0, min(580.0, gz))
        await self.cmd({"type": "set_camera", "drone": drone["id"], "pitch": pitch, "mode": mode})
        await self.cmd({"type": "goto", "drone": drone["id"], "target": [round(gx, 1), round(gz, 1)], "altitude": alt})
        return f"{drone['id']} -> {what} (alt {alt} m, {pitch}, {mode})"

    def watch(self, ids: list[str]) -> None:
        for d in list(self.viewers):
            if d not in ids:
                self.viewers.pop(d).stop = True
        for d in ids:
            if d not in self.viewers:
                v = Viewer(d)
                v.start()
                self.viewers[d] = v

    # ------------------------------------------------------------------ situations

    async def happenings(self, k: int, live: dict) -> None:
        f = self.forest
        if k % 9 == 2:      # ~ toutes les 3 min : départ de feu en forêt
            await self.cmd({"type": "ignite", "position": [round(self.rng.uniform(f[0] + 30, f[2] - 30), 1),
                                                            round(self.rng.uniform(f[1] + 30, f[3] - 30), 1)]})
            print("   + départ de feu")
        if k % 12 == 5:     # braconniers
            await self.cmd({"type": "spawn_poachers", "position": "random"})
            print("   + braconniers")
        if k % 4 == 1:      # un blessé (près d'une personne, sinon un promeneur isolé)
            people = live.get("people", [])
            if people and self.rng.random() < 0.7:
                p = self.rng.choice(people)
                pos = [p[0], p[1]]
            else:
                z = self.rng.choice(self.parks)
                pos = [z["center"][0] + self.rng.uniform(-60, 60), z["center"][1] + self.rng.uniform(-60, 60)]
            await self.cmd({"type": "injure", "position": [round(pos[0], 1), round(pos[1], 1)]})
            print("   + blessé")
        if k % 15 == 8:
            await self.cmd({"type": "rain", "duration": 60, "intensity": self.rng.choice(["bruine", "pluie", "averse"])})
            print("   + pluie")


async def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m server.dataset_director")
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--name", default="synthetique")
    ap.add_argument("--drones", type=int, default=4, help="drones filmés en grand format en même temps")
    ap.add_argument("--every", type=int, default=6, help="1 image enregistrée sur N")
    ap.add_argument("--empty-keep", type=float, default=0.25, help="part des images sans objet conservées")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rng = random.Random(args.seed)
    while True:   # simulation connectée ET carte reçue (elle suit de peu la connexion)
        st = get("/api/status")
        if st.get("sim_connected") and st.get("map_seed") is not None:
            break
        print("En attente de la simulation (Godot en fenêtre)…")
        time.sleep(3)
    seed = st["map_seed"]
    meta = get(f"/api/maps/{seed}")["meta"]
    st = post("/api/dataset", {"action": "start", "name": args.name, "every": args.every, "empty_keep": args.empty_keep})
    print("Enregistrement :", st["dir"])
    t_end = time.time() + args.minutes * 60
    async with websockets.connect(WS, max_size=None) as ws:
        async def drain():
            try:
                while True:
                    await ws.recv()
            except Exception:  # noqa: BLE001
                pass
        dr = asyncio.create_task(drain())
        director = Director(ws, meta, rng)
        k = 0
        try:
            while time.time() < t_end:
                live = get("/api/live")
                drones = [u for u in live.get("units", []) if u["kind"] == "drone"
                          and (u.get("battery") or 0) > 40 and u["state"] not in ("CHARGING", "RETURN_BASE")]
                rng.shuffle(drones)
                chosen = drones[:args.drones]
                director.watch([d["id"] for d in chosen])
                w = live.get("world", {})
                print(f"[{time.strftime('%H:%M:%S')}] t={live.get('t', 0):7.1f}s {w.get('clock', '')} "
                      f"{'nuit' if w.get('is_night') else 'jour'} — {get('/api/dataset')['images']} images")
                for d in chosen:
                    print("   ", await director.shoot(d, live))
                await director.happenings(k, live)
                k += 1
                await asyncio.sleep(20)
        finally:
            director.watch([])
            await director.cmd({"type": "release", "drone": "all"})
            await asyncio.sleep(0.5)
            dr.cancel()
            st = post("/api/dataset", {"action": "stop"})
            print("Terminé :", st["images"], "images dans", args.name)


if __name__ == "__main__":
    asyncio.run(main())
