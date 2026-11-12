"""Pont WebSocket vers le poste de commandement (server/, route /sim) — même protocole que le
pont Godot (scripts/orchestration/external_bridge.gd) : run_start, map, event, log, radio,
telemetry, run_end ; reçoit les ordres de l'opérateur ({"type": "command", "action": {..}}).
Sans serveur, la simulation continue et le pont réessaie périodiquement."""
from __future__ import annotations

import asyncio
import base64
import json
import time

import numpy as np
import websockets

from .engine import Simulation

MAX_QUEUE = 300


class Bridge:
    def __init__(self, sim: Simulation, url: str, telemetry_hz: float = 1.0, live_hz: float = 5.0, retry_s: float = 5.0):
        self.sim = sim
        self.url = url
        self.rec_period = 1.0 / telemetry_hz if telemetry_hz > 0 else 0.0
        self.live_period = 1.0 / live_hz if live_hz > 0 else 0.2
        self.retry_s = retry_s
        self.ws = None
        self.connected = False
        self.queue: list[str] = []            # événements et radio émis hors connexion
        self.last_rec_t = float("-inf")
        self.truth_sent = sim.fire.base.copy()
        self.known_sent = sim.fire.base.copy()
        self._map_msg: str | None = None
        self.stopped = False

    # ------------------------------------------------------------- messages
    def _map(self) -> str:
        if self._map_msg is None:
            t0 = time.perf_counter()
            meta = self.sim.world.map_meta(self.sim.seed)
            meta["build_ms"] = round((time.perf_counter() - t0) * 1000)
            png = base64.b64encode(self.sim.world.relief_png()).decode("ascii")
            self._map_msg = json.dumps({"type": "map", "seed": self.sim.seed, "png": png, "meta": meta})
        return self._map_msg

    def _fire_changes(self) -> dict:
        st = self.sim.fire.state
        idx = np.flatnonzero(st != self.truth_sent)
        truth = [[int(i), int(st.flat[i])] for i in idx]
        self.truth_sent.flat[idx] = st.flat[idx]
        if self.sim.cfg.get("known_fire", "verite") == "verite":
            kidx = np.flatnonzero(st != self.known_sent)
            known = [[int(i), int(st.flat[i])] for i in kidx]
            self.known_sent.flat[kidx] = st.flat[kidx]
        else:
            known = []
        return {"truth": truth, "known": known}

    def _telemetry(self) -> dict:
        sim = self.sim
        rec = False
        if self.rec_period > 0 and sim.t - self.last_rec_t >= self.rec_period - 1e-3:
            rec = True
            self.last_rec_t = sim.t
        return {"type": "telemetry", "t": round(sim.t, 2), "rec": rec, "parks": [], "sim": sim.sim_block(),
                "units": [], "people": [], "fire": self._fire_changes(), "casualties": [], "video": {},
                "world": sim.world_state()}

    def _drain(self) -> list[str]:
        out = [json.dumps(m, ensure_ascii=False) for m in self.sim.outbox]
        self.sim.outbox.clear()
        return out

    # ------------------------------------------------------------- boucle
    async def run(self) -> None:
        while not self.stopped:
            try:
                async with websockets.connect(self.url, max_size=16 * 1024 * 1024, ping_interval=20) as ws:
                    self.ws = ws
                    await self._on_connected(ws)
                    await asyncio.gather(self._sender(ws), self._receiver(ws))
            except websockets.ConnectionClosedError as exc:
                if exc.rcvd and exc.rcvd.code == 4001:
                    self.sim.log("Une autre simulation s'est connectée au poste de commandement : pont arrêté", "warn")
                    self.stopped = True
            except (OSError, websockets.WebSocketException, asyncio.TimeoutError):
                pass
            if self.connected:
                self.connected = False
                self.sim.log("Poste de commandement déconnecté", "warn")
            else:
                # hors connexion : on garde événements et radio (pas le journal)
                for m in self._drain():
                    if '"type": "log"' not in m[:20] and len(self.queue) < MAX_QUEUE:
                        self.queue.append(m)
            if not self.stopped:
                await asyncio.sleep(self.retry_s)

    async def _on_connected(self, ws) -> None:
        # run_start toujours en premier : le serveur y rattache tout ce qui suit
        await ws.send(json.dumps(self.sim.run_start(), ensure_ascii=False))
        await ws.send(self._map())
        self.truth_sent = self.sim.fire.base.copy()
        self.known_sent = self.sim.fire.base.copy()
        self.last_rec_t = float("-inf")
        self.connected = True
        self.sim.log(f"Poste de commandement connecté ({self.url})")
        for m in self.queue:
            await ws.send(m)
        self.queue.clear()

    async def _sender(self, ws) -> None:
        while True:
            for m in self._drain():
                await ws.send(m)
            await ws.send(json.dumps(self._telemetry(), ensure_ascii=False))
            await asyncio.sleep(self.live_period)

    async def _receiver(self, ws) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            try:
                d = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            kind = d.get("type")
            if kind == "command" and isinstance(d.get("action"), dict):
                self.sim.command(d["action"])
            elif kind == "radio":
                self.sim.log(f"Message du PC à « {d.get('service', 'pc')} » : {d.get('text', '')}", "cmd")
            elif kind in ("action", "actions", "rules"):
                self.sim.log("Mode décideur du serveur : orchestrateur Python prévu en phase 3", "warn")

    async def close(self) -> None:
        self.stopped = True
        if self.ws is not None and self.connected:
            try:
                await self.ws.send(json.dumps({"type": "run_end", "t": round(self.sim.t, 2), "reason": "fermeture"}))
                await self.ws.close()
            except Exception:  # noqa: BLE001
                pass
