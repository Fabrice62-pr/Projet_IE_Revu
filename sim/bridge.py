"""Pont WebSocket vers le poste de commandement (server/, route /sim) — même protocole que le
pont Godot (scripts/orchestration/external_bridge.gd) : run_start, map, event, log, radio,
telemetry, run_end ; reçoit les ordres de l'opérateur ({"type": "command", "action": {..}}).
Sans serveur, la simulation continue et le pont réessaie périodiquement."""
from __future__ import annotations

import asyncio
import base64
import json
import time

import io
import struct

import numpy as np
import websockets
from PIL import Image

from .drones.sensors import thermal_rgb

from .engine import Simulation

MAX_QUEUE = 300


def thermal_jpeg(frame: np.ndarray) -> bytes:
    """Image envoyée au poste de commandement (320 × 240, gain automatique) ; même rendu pour le jeu de données YOLO."""
    buf = io.BytesIO()
    Image.fromarray(thermal_rgb(frame), "RGB").resize((320, 240), Image.BICUBIC).save(buf, "JPEG", quality=80)
    return buf.getvalue()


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
        self.background = False                # vignettes du mur vidéo demandées par un dashboard
        self._sent_frame: dict[str, float] = {}
        self._sent_real: dict[str, float] = {}
        self._fps: dict[str, list[float]] = {}

    # ------------------------------------------------------------- messages
    def _map(self) -> str:
        if self._map_msg is None:
            t0 = time.perf_counter()
            meta = self.sim.world.map_meta(self.sim.seed)
            meta["places"] += self.sim.civil.map_places()     # sites de visiteurs (parcs de loisirs)
            meta["places"] += self.sim.fleet.map_places()     # postes de Largueurs actifs
            meta["drone_base"] = self.sim.fleet.base_layout() # plots et mât de la base (vue 3D)
            meta["build_ms"] = round((time.perf_counter() - t0) * 1000)
            png = base64.b64encode(self.sim.world.relief_png()).decode("ascii")
            self._map_msg = json.dumps({"type": "map", "seed": self.sim.seed, "png": png, "meta": meta})
        return self._map_msg

    def _fire_changes(self) -> dict:
        st = self.sim.fire.state
        idx = np.flatnonzero(st != self.truth_sent)
        truth = [[int(i), int(st.flat[i])] for i in idx]
        self.truth_sent.flat[idx] = st.flat[idx]
        mode = self.sim.cfg.get("known_fire", "drones")
        kn = st if mode == "verite" else self.sim.fleet.known if mode == "drones" else None
        known = []
        if kn is not None:
            kidx = np.flatnonzero(kn != self.known_sent)
            known = [[int(i), int(kn.flat[i])] for i in kidx]
            self.known_sent.flat[kidx] = kn.flat[kidx]
        return {"truth": truth, "known": known}

    def _telemetry(self) -> dict:
        sim = self.sim
        rec = False
        if self.rec_period > 0 and sim.t - self.last_rec_t >= self.rec_period - 1e-3:
            rec = True
            self.last_rec_t = sim.t
        return {"type": "telemetry", "t": round(sim.t, 2), "rec": rec, "parks": sim.civil.parks(), "sim": sim.sim_block(),
                "units": sim.fleet.units() + sim.ground.units() + sim.civil.units(),
                "people": sim.ground.people() + sim.civil.people(),
                "fire": self._fire_changes(), "casualties": sim.civil.casualties_telemetry(sim.t),
                "radio": sim.fleet.radio_state(), "incidents": sim.fleet.incidents_state(), "patrols": sim.fleet.patrols.state(),
                "coverage_run": sim.coverage.run.state(),
                "video": self._video_state(), "yolo": {"model": sim.judge.model, "on": sim.judge.enabled}, "world": sim.world_state()}

    # ------------------------------------------------------------- vidéo thermique
    def _video_state(self) -> dict:
        now = time.monotonic()
        cams = {}
        for d in self.sim.fleet.drones:
            if d.id not in self.sim.fleet.thermal:
                continue
            ts = [x for x in self._fps.get(d.id, []) if now - x < 3.0]
            self._fps[d.id] = ts
            pitch = d.cam_pitch if d.cam_pitch is not None else (d.task or {}).get("pitch")
            if pitch is None:
                pitch = self.sim.fleet.thermal[d.id].pitch
            cams[d.id] = {"thermal": True, "w": 32, "h": 24, "fps": round(len(ts) / 3.0, 1), "mode": "thermique",
                          "pitch": "verticale" if pitch <= -70 else "avant" if pitch >= -20 else "oblique",
                          "model": self.sim.fleet.thermal[d.id].model}
        return {"enabled": True, "engine": "sim", "cams": cams}

    def _frame_bytes(self, d) -> bytes:
        head = {"drone": d.id, "t": round(d.frame_t, 2), "mode": "thermique", "w": 320, "h": 240,
                "x": round(d.x, 1), "z": round(d.z, 1), "alt": round(d.agl(), 1),
                "tmin": round(float(d.frame.min()), 1), "tmax": round(float(d.frame.max()), 1),
                "capteur": self.sim.fleet.thermal[d.id].model, **d.frame_info}
        h = json.dumps(head).encode("utf-8")
        return struct.pack(">I", len(h)) + h + thermal_jpeg(d.frame)

    async def _send_frames(self, ws) -> None:
        """Images thermiques : drones regardés (à chaque nouvelle image), vignettes toutes les 3 s."""
        now = time.monotonic()
        focus = set(self.sim.fleet.focus)
        for d in self.sim.fleet.drones:
            if d.frame is None or not d.flying or self._sent_frame.get(d.id) == d.frame_t:
                continue
            wait = now - self._sent_real.get(d.id, 0)        # YOLO note les images où le seuil voit un point chaud
            hot = self.sim.judge.active and bool(d.frame_info.get("det")) and wait > 0.5
            if d.id not in focus and not hot and not (self.background and wait > 3.0):
                continue
            await ws.send(self._frame_bytes(d))
            self._sent_frame[d.id] = d.frame_t
            self._sent_real[d.id] = now
            self._fps.setdefault(d.id, []).append(now)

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
                self.sim.judge.set_model(None)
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
        if self.sim.coverage.message is not None:      # planification en cours : le serveur la garde pour les dashboards
            await ws.send(json.dumps(self.sim.coverage.message, ensure_ascii=False))
        for m in self.queue:
            await ws.send(m)
        self.queue.clear()

    async def _sender(self, ws) -> None:
        sent_rules = None
        while True:
            for m in self._drain():
                await ws.send(m)
            if self.sim.orch is not None and self.sim.orch.text is not sent_rules:   # règles rechargées
                sent_rules = self.sim.orch.text
                await ws.send(json.dumps({"type": "rules_state", "text": sent_rules, "count": len(self.sim.orch.rules),
                                          "path": str(self.sim.orch.path.name)}, ensure_ascii=False))
            await ws.send(json.dumps(self._telemetry(), ensure_ascii=False))
            await self._send_frames(ws)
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
            elif kind == "vision_result":               # boîtes de YOLO sur une image envoyée
                self.sim.judge.on_result(str(d.get("drone")), d.get("t"), d.get("det") or [])
            elif kind == "analyzer_status":
                self.sim.judge.set_model(d.get("model") or None)
            elif kind == "radio":
                self.sim.log(f"Message du PC à « {d.get('service', 'pc')} » : {d.get('text', '')}", "cmd")
            elif kind == "video_config":
                f = d.get("focus")
                self.sim.fleet.focus = [str(x) for x in f] if isinstance(f, list) else []
                self.background = bool(d.get("background", False))
            elif kind == "rules":                       # règles envoyées par le PC (page « Règles »)
                orch = self.sim.orch
                text = str(d.get("text", ""))
                err = orch.save(text) if d.get("save") else orch.set_rules_text(text)
                if err:
                    self.sim.log(f"Règles refusées : {err}", "warn")
                await ws.send(json.dumps({"type": "rules_ack", "req": d.get("req"), "ok": not err, "error": err or None,
                                          "count": len(orch.rules)}, ensure_ascii=False))
            elif kind in ("action", "actions"):         # mode « décideur » du serveur (Python ou n8n)
                ev = d.get("event") if isinstance(d.get("event"), dict) else {}
                acts = [d.get("action")] if kind == "action" else d.get("actions") or []
                for a in acts:
                    if isinstance(a, dict):
                        self.sim.orch.execute(a, dict(ev))

    async def close(self) -> None:
        self.stopped = True
        if self.ws is not None and self.connected:
            try:
                await self.ws.send(json.dumps({"type": "run_end", "t": round(self.sim.t, 2), "reason": "fermeture"}))
                await self.ws.close()
            except Exception:  # noqa: BLE001
                pass
