"""python -m sim [--config data/sim/config.json] [--zone ifrane] [--seed N] [--url ws://...] [--speed i]

Lance la simulation en temps réel (accélérable) et la connecte au poste de commandement
(python -m server, puis http://127.0.0.1:8765/). Ctrl+C pour arrêter proprement."""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
import traceback
from pathlib import Path

from .bridge import Bridge
from .engine import Simulation, load_config

MAX_STEPS_PER_FRAME = 400     # rattrapage borné si le calcul prend du retard


async def sim_loop(sim: Simulation) -> None:
    acc = 0.0
    last = time.perf_counter()
    while True:
        await asyncio.sleep(0.02)
        now = time.perf_counter()
        real = now - last
        last = now
        sim.poll_links()                                # MAVLink : en temps réel, même en pause
        if sim.paused:
            continue
        acc += real * sim.speed
        n = 0
        while acc >= sim.dt and n < MAX_STEPS_PER_FRAME:
            try:
                sim.step()
            except Exception:  # noqa: BLE001 — erreur interne : on la signale et on met en pause
                tb = traceback.format_exc()
                print(tb)
                sim.paused = True
                sim.log("Erreur interne de la simulation (pause automatique) : "
                        + tb.strip().splitlines()[-1] + " — détail dans la console de python -m sim", "warn")
                break
            acc -= sim.dt
            n += 1
        if n == MAX_STEPS_PER_FRAME:
            acc = 0.0      # trop lent pour cette vitesse : on ralentit plutôt que d'accumuler du retard


BILANS = Path(__file__).resolve().parent.parent / "data" / "bilans"


def write_bilan(sim: Simulation) -> None:
    """Bilan de la simulation en cours : data/bilans/simulation-<uid>.json (page « Bilan » du PC)."""
    import json
    BILANS.mkdir(parents=True, exist_ok=True)
    rep = dict(sim.bilan.report(), type="simulation", date=time.strftime("%Y-%m-%d %H:%M"))
    (BILANS / f"simulation-{sim.uid}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")


async def save_bilan(sim: Simulation) -> None:
    last = -1.0
    while True:
        await asyncio.sleep(5.0)
        if sim.t - last >= 600.0:               # toutes les 10 minutes simulées
            last = sim.t
            write_bilan(sim)


async def main_async(args) -> None:
    cfg = load_config(Path(args.config) if args.config else None)
    if args.zone:
        cfg["zone"] = args.zone
    if args.seed is not None:
        cfg["seed"] = args.seed
    if args.speed is not None:
        cfg["speed_index"] = args.speed
    b = cfg.get("bridge", {})
    sim = Simulation(cfg)
    bridge = Bridge(sim, args.url or b.get("url", "ws://127.0.0.1:8765/sim"), b.get("telemetry_hz", 1.0),
                    b.get("live_hz", 5.0), b.get("retry_s", 5.0))
    tasks = [asyncio.create_task(sim_loop(sim)), asyncio.create_task(bridge.run()), asyncio.create_task(save_bilan(sim))]
    try:
        await asyncio.gather(*tasks)
    finally:
        write_bilan(sim)
        await bridge.close()
        for t in tasks:
            t.cancel()


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m sim", description="Simulation géoréférencée (feu, météo, drones)")
    p.add_argument("--config")
    p.add_argument("--zone")
    p.add_argument("--seed", type=int)
    p.add_argument("--url")
    p.add_argument("--speed", type=int, help="indice de vitesse au démarrage (voir config « speeds »)")
    args = p.parse_args()
    if sys.stdout.isatty():
        sys.stdout.reconfigure(errors="replace")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        print("Simulation arrêtée")


if __name__ == "__main__":
    main()
