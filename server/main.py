"""Serveur du poste de commandement (FastAPI).

    Godot  --WebSocket /sim-->  serveur  --> base SQLite (server/data/simulations.db)
                     <--ordres--   |
                                   +<-> WebSocket /dashboard (flux en direct + ordres de l'opérateur)
                                   +--> dashboard web  http://127.0.0.1:8765/
                                   +--> API REST /api/... (consultation des simulations)

Protocole Godot -> serveur (JSON, un message par trame) : voir scripts/orchestration/external_bridge.gd
    run_start, map, event, log, radio, telemetry (flux temps réel, "rec" = à enregistrer), run_end
Serveur -> Godot :
    {"type": "command", "action": {..}}       ordre de l'opérateur (validé, voir commands.py)
    {"type": "radio", "service", "text"}      message de l'opérateur à un service
    {"type": "action", "action": {..}, ...}   mode « décideur » uniquement (policy.py)
Dashboard -> serveur :
    {"type": "command", "action": {..}, "req": n}  /  {"type": "radio", "service", "text", "req": n}
Serveur -> dashboard :
    {"type": "hello", ...état courant...}, puis tous les messages de la simulation, et
    {"type": "ack", "req": n, "ok": bool, "error": ..} en réponse à chaque ordre.

Documentation interactive de l'API : http://127.0.0.1:8765/docs
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import mimetypes
import shutil
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import commands
from . import db as dbmod
from . import history
from . import policy
from . import video as videomod
from . import vision as visionmod
from . import analysis as analysismod

MODES = ("observateur", "decideur")
STATIC_DIR = Path(__file__).resolve().parent / "static"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"   # clés d'API locales (jamais versionnées)


def _env_value(name: str) -> str | None:
    """Valeur `NOM=valeur` du fichier .env (relu à chaque appel : une clé ajoutée sert sans redémarrer)."""
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == name:
                return v.strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None

# sous Windows, le registre peut associer .js à text/plain : les navigateurs refusent alors les modules
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("model/gltf-binary", ".glb")   # modèles 3D des drones (vue 3D)


class Settings:
    mode = "observateur"
    db_path: Path = dbmod.DEFAULT_PATH

    @property
    def maps_dir(self) -> Path:
        return self.db_path.parent / "maps"

    @property
    def captures_dir(self) -> Path:
        return self.db_path.parent / "captures"

    @property
    def dataset_root(self) -> Path:
        return self.db_path.parent / "dataset"


settings = Settings()


def _dump(msg: dict) -> str:
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":"))


class DashboardHub:
    """Diffusion vers les dashboards connectés. Chaque client a sa propre file bornée :
    un navigateur lent ne ralentit jamais la simulation (ses messages les plus anciens sont abandonnés)."""

    def __init__(self) -> None:
        self.clients: dict[WebSocket, asyncio.Queue] = {}

    def broadcast(self, text: str) -> None:
        for q in self.clients.values():
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(text)

    def send_to(self, ws: WebSocket, msg: dict) -> None:
        q = self.clients.get(ws)
        if q is not None and not q.full():
            q.put_nowait(_dump(msg))


class LiveState:
    """État courant de la simulation, gardé en mémoire pour qu'un dashboard qui se connecte
    en cours de route reçoive tout de suite la carte, les positions, le feu et l'historique récent."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.map_seed: int | None = None
        self.telemetry: dict | None = None          # dernier flux temps réel (sans les changements du feu)
        self.fire_truth: dict[int, int] = {}        # cellule -> état (hors état initial)
        self.fire_known: dict[int, int] = {}
        self.radio: deque = deque(maxlen=300)
        self.logs: deque = deque(maxlen=300)
        self.events: deque = deque(maxlen=150)
        self.rules_text: str | None = None          # règles en vigueur dans la simulation
        self.coverage: dict | None = None           # planification de la surveillance (sim/coverage.py)
        self.coverage_export: tuple[str, bytes] | None = None   # dernier export QGroundControl (nom, .zip)

    def apply_fire(self, fire: dict) -> None:
        for c in fire.get("truth") or []:
            self.fire_truth[int(c[0])] = int(c[1])
        for c in fire.get("known") or []:
            self.fire_known[int(c[0])] = int(c[1])


class State:
    def __init__(self) -> None:
        self.db: dbmod.Database | None = None
        self.hub = DashboardHub()
        self.live = LiveState()
        self.sim_ws: WebSocket | None = None
        self.current_run: int | None = None
        self.last_t = 0.0
        self.video = videomod.VideoHub()
        self.vision = visionmod.VisionStore()
        self.analyzer = analysismod.AnalyzerLink()
        self.yolo_to_sim = False           # vision.yolo : la simulation reçoit les boîtes de YOLO (avis, décision du PC)
        self.events_source = "simulee"     # vision.events_source : simulee | yolo | both
        self.people_period = 2.0           # external_bridge.people_record_s : piétons enregistrés pour le replay
        self.people_last = float("-inf")   # prochain instant (simulé) où enregistrer les piétons
        self.video.on_viewers_change = lambda: asyncio.get_running_loop().create_task(send_video_config())
        self.rules_waiters: dict[int, asyncio.Future] = {}   # POST /api/rules en attente de la simulation
        self.rules_req = 0

    @property
    def sim_connected(self) -> bool:
        return self.sim_ws is not None

    def status(self) -> dict:
        return {
            "type": "status",
            "mode": settings.mode,
            "decision_source": policy.source_name() if settings.mode == "decideur" else None,
            "sim_connected": self.sim_connected,
            "current_run": self.current_run,
            "sim_time": self.last_t,
            "map_seed": self.live.map_seed,
            "schema_version": self.db.version if self.db else None,
            "dashboards": len(self.hub.clients),
            "analyzer": self.analyzer.model if self.analyzer.ws is not None else None,
            "vision_events_source": self.events_source,
        }

    def hello(self) -> dict:
        lv = self.live
        return {
            **self.status(),
            "type": "hello",
            "telemetry": lv.telemetry,
            "fire": {"truth": list(lv.fire_truth.items()), "known": list(lv.fire_known.items())},
            "radio": list(lv.radio),
            "logs": list(lv.logs),
            "events": list(lv.events),
            "coverage": lv.coverage,
        }


state = State()


def _on_frame_analysis(frame, run_id) -> None:
    """Détections d'une image : diffusion aux dashboards, archivage automatique, jeu de données."""
    head = frame.head
    if "det" not in head and "truth" not in head:
        return
    if state.hub.clients:
        state.hub.broadcast(_dump(state.vision.message(head, run_id)))
    hits = state.vision.to_archive(head) if state.events_source != "yolo" else []
    if hits and run_id is not None:
        folder = settings.captures_dir / f"run_{run_id}"
        folder.mkdir(parents=True, exist_ok=True)
        t = float(head.get("t") or 0.0)
        name = f"det_{head.get('drone')}_{t:08.1f}s_{'-'.join(hits)}.jpg"
        (folder / name).write_bytes(frame.jpeg)
        state.db.add_image(run_id, t, str(head.get("drone")), f"/captures/run_{run_id}/{name}", "detection", head)
    state.vision.dataset_add(head, frame.jpeg, run_id)


async def _on_yolo_result(res: dict, frame) -> None:
    """Résultat du service YOLO pour une image : dashboard, mesures face à la vérité, simulation, archive."""
    head = dict(frame.head)
    det = res.get("det") or []
    state.analyzer.record(det, head.get("truth") or [], float(res.get("ms") or 0))
    run_id = state.current_run
    if state.hub.clients:
        msg = state.vision.message({**head, "det": det, "source": "yolo"}, run_id)
        msg["model"] = res.get("model")
        state.hub.broadcast(_dump(msg))
        if time.time() - state.analyzer.last_metrics >= 2.0:
            state.analyzer.last_metrics = time.time()
            state.hub.broadcast(_dump(state.analyzer.metrics()))
    if (state.events_source in ("yolo", "both") or state.yolo_to_sim) and state.sim_ws is not None:
        try:
            await state.sim_ws.send_text(_dump({"type": "vision_result", "drone": head.get("drone"), "t": head.get("t"),
                                                "det": det, "model": res.get("model")}))
        except Exception:  # noqa: BLE001 — simulation en cours de déconnexion
            pass
    if state.events_source == "yolo" and run_id is not None:
        yhead = {**head, "det": det, "source": "yolo"}
        hits = state.vision.to_archive(yhead)
        if hits:
            folder = settings.captures_dir / f"run_{run_id}"
            folder.mkdir(parents=True, exist_ok=True)
            t = float(head.get("t") or 0.0)
            name = f"yolo_{head.get('drone')}_{t:08.1f}s_{'-'.join(hits)}.jpg"
            (folder / name).write_bytes(frame.jpeg)
            state.db.add_image(run_id, t, str(head.get("drone")), f"/captures/run_{run_id}/{name}", "detection", yhead)


async def send_analyzer_status() -> None:
    """Dit à la simulation si un analyseur YOLO est connecté."""
    if state.sim_ws is None or not state.yolo_to_sim:
        return
    try:
        await state.sim_ws.send_text(_dump({"type": "analyzer_status",
                                            "model": state.analyzer.model if state.analyzer.ws is not None else None}))
    except Exception:  # noqa: BLE001 — simulation en cours de déconnexion
        pass


async def analyzer_socket(ws: WebSocket) -> None:
    """Service d'analyse YOLO (python -m server.analyzer) : une image envoyée, un résultat reçu."""
    await ws.accept()
    link = state.analyzer
    try:
        hello = json.loads(await ws.receive_text())
        link.ws = ws
        link.model = str(hello.get("model"))
        print(f"Service d'analyse connecté (modèle {link.model})")
        state.hub.broadcast(_dump(state.status()))
        await send_analyzer_status()
        while True:
            frame = await link.next_frame(state.video.focus())
            await ws.send_bytes(analysismod.pack({**frame.head, "seq": frame.seq}, frame.jpeg))
            res = json.loads(await ws.receive_text())
            if not res.get("skip"):
                await _on_yolo_result(res, frame)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if link.ws is ws:
            link.ws = None
            link.pending.clear()
            print("Service d'analyse déconnecté")
            state.hub.broadcast(_dump(state.status()))
            await send_analyzer_status()


async def send_video_config() -> None:
    """Dit à Godot quels drones sont regardés (grand format, cadence élevée) et s'il faut
    produire les vignettes de fond (au moins un dashboard ouvert)."""
    if state.sim_ws is None:
        return
    try:
        await state.sim_ws.send_text(_dump({"type": "video_config", "focus": state.video.focus(),
                                            "background": len(state.hub.clients) > 0}))
    except Exception:  # noqa: BLE001 — simulation en cours de déconnexion
        pass


async def _committer() -> None:
    while True:
        await asyncio.sleep(1.0)
        if state.db and state.db.dirty:
            state.db.commit()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state.db = dbmod.Database(settings.db_path)
    settings.maps_dir.mkdir(parents=True, exist_ok=True)
    settings.captures_dir.mkdir(parents=True, exist_ok=True)
    task = asyncio.create_task(_committer())
    print(f"Base : {settings.db_path} (schéma v{state.db.version})")
    print(f"Mode : {settings.mode}" + (f" — décisions : {policy.source_name()}" if settings.mode == "decideur" else ""))
    try:
        yield
    finally:
        task.cancel()
        state.db.close()


app = FastAPI(title="Orchestrateur de drones — poste de commandement", lifespan=lifespan)
app.add_api_websocket_route("/analyzer", analyzer_socket)   # service d'analyse YOLO (lot E2)


# ======================================================================= simulation

def _save_map(msg: dict) -> int | None:
    try:
        seed = int(msg.get("seed"))
        png = base64.b64decode(str(msg.get("png", "")))
    except (TypeError, ValueError):
        return None
    d = settings.maps_dir
    (d / f"{seed}.png").write_bytes(png)
    (d / f"{seed}.json").write_text(json.dumps(msg.get("meta") or {}, ensure_ascii=False), encoding="utf-8")
    return seed


@app.websocket("/sim")
async def sim_socket(ws: WebSocket) -> None:
    await ws.accept()
    old = state.sim_ws
    if old is not None:
        # nouveau monde (touche N) avant que l'ancienne connexion soit fermée, ou deuxième instance
        # du jeu : la nouvelle prend la place. Code 4001 : l'ancienne ne doit PAS se reconnecter
        # (sinon deux simulations se chasseraient l'une l'autre toutes les 5 s).
        try:
            await old.close(code=4001, reason="remplacée par une autre simulation")
        except Exception:  # noqa: BLE001 — déjà fermée
            pass
    db = state.db
    run_id: int | None = None
    state.sim_ws = ws
    state.video.reset()
    print("Simulation connectée")
    state.hub.broadcast(_dump(state.status()))
    await send_video_config()
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("bytes") is not None:   # image d'une caméra embarquée
                frame = videomod.parse_frame(message["bytes"])
                if frame is not None:
                    await state.video.push(frame)
                    _on_frame_analysis(frame, run_id)
                    state.analyzer.offer(frame)
                continue
            raw = message.get("text")
            if raw is None:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            t = msg.get("t", state.last_t)
            if isinstance(t, (int, float)):
                state.last_t = float(t)

            if kind == "run_start":
                run_id = db.start_run(msg)
                state.current_run = run_id
                state.live.reset()
                state.vision.configure(msg.get("config") or {})
                state.events_source = str(((msg.get("config") or {}).get("vision") or {}).get("events_source", "simulee"))
                state.yolo_to_sim = bool((((msg.get("config") or {}).get("vision") or {}).get("yolo") or {}).get("actif"))
                await send_analyzer_status()
                try:
                    state.people_period = float(((msg.get("config") or {}).get("external_bridge") or {}).get("people_record_s", 2.0))
                except (TypeError, ValueError):
                    state.people_period = 2.0
                state.people_last = float("-inf")
                state.vision.reset()
                state.live.rules_text = msg.get("rules_text") or None
                db.commit()
                print(f"Simulation n°{run_id} — scénario « {msg.get('scenario') or '-'} », graine {msg.get('seed')}")
            elif run_id is None:
                # ancien client sans run_start : on ouvre une simulation anonyme
                run_id = db.start_run({"t": t})
                state.current_run = run_id
            msg["run_id"] = run_id

            if kind == "rules_state":                  # règles (re)chargées par la simulation
                state.live.rules_text = str(msg.get("text") or "")
                continue
            if kind == "coverage_export":              # export QGroundControl : archive gardée, lien diffusé
                try:
                    data = base64.b64decode(msg.get("zip_b64") or "")
                except ValueError:
                    continue
                state.live.coverage_export = (str(msg.get("name") or "plan-surveillance.zip"), data)
                state.hub.broadcast(_dump({k: v for k, v in msg.items() if k != "zip_b64"} | {"url": "/api/coverage/export"}))
                continue
            if kind == "coverage":                     # planification : gardée, diffusée, pas enregistrée en base
                state.live.coverage = msg if msg.get("phase") != "vide" else None
                state.hub.broadcast(_dump(msg))
                continue
            if kind == "rules_ack":
                fut = state.rules_waiters.pop(int(msg.get("req") or 0), None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
                continue
            if kind == "map":
                seed = _save_map(msg)
                state.live.map_seed = seed
                meta = msg.get("meta") or {}
                print(f"Carte reçue (graine {seed}, calculée en {meta.get('build_ms', '?')} ms)")
                state.hub.broadcast(_dump({"type": "map", "seed": seed, "run_id": run_id}))
                continue   # l'image n'est pas diffusée : les dashboards la téléchargent (/api/maps/...)
            if kind == "telemetry":
                fire = msg.get("fire") or {}
                if fire:
                    state.live.apply_fire(fire)
                    db.add_fire_changes(run_id, t, fire)
                if msg.get("rec"):
                    db.add_telemetry(run_id, msg)
                    tf = float(t) if isinstance(t, (int, float)) else state.last_t
                    # piétons sur une grille régulière (people_record_s) : en accéléré, les échantillons
                    # enregistrés tombent toutes les 1,6 s ; on garde en moyenne un sur « période »
                    due = state.people_last
                    if state.people_period > 0 and (tf >= due - 0.01 or tf < due - 2 * state.people_period):
                        db.add_people(run_id, msg)
                        nxt = due + state.people_period
                        state.people_last = nxt if tf - nxt < state.people_period else tf + state.people_period
                state.live.telemetry = {k: v for k, v in msg.items() if k != "fire"}
            elif kind == "event":
                db.add_event(run_id, msg)
                ev_name = str(msg.get("name", ""))
                if ev_name.startswith(("casualty_", "ambulance_")) and isinstance(msg.get("data"), dict):
                    db.casualty_event(run_id, ev_name, t, msg["data"])
                if ev_name.startswith("vision_") and isinstance(msg.get("data"), dict):
                    db.add_detection(run_id, t, msg["data"])
                state.live.events.append({k: v for k, v in msg.items() if k != "world"})
                if settings.mode == "decideur":
                    actions = await policy.decide(msg)
                    for a in actions:
                        db.add_command(run_id, t, policy.source_name(), a)
                        await ws.send_text(_dump({"type": "action", "action": a, "event": msg.get("data", {})}))
            elif kind == "log":
                db.add_log(run_id, msg)
                state.live.logs.append(msg)
            elif kind == "radio":
                db.add_message(run_id, msg)
                state.live.radio.append(msg)
            elif kind == "run_end":
                db.end_run(run_id, t, str(msg.get("reason") or "fin"))
                print(f"Simulation n°{run_id} terminée ({msg.get('reason') or 'fin'})")
                run_id = None
                if state.sim_ws is ws:
                    state.current_run = None

            state.hub.broadcast(_dump(msg))
    except WebSocketDisconnect:
        pass
    finally:
        if run_id is not None:
            db.end_run(run_id, state.last_t, "déconnexion", only_if_open=True)
        if state.sim_ws is ws:   # sinon une nouvelle simulation a déjà pris la place
            state.sim_ws = None
            state.current_run = None
            print("Simulation déconnectée")
            state.hub.broadcast(_dump(state.status()))


# ======================================================================= dashboard

async def _operator(ws: WebSocket, msg: dict) -> None:
    """Ordre ou message de l'opérateur : validé, enregistré, transmis à la simulation."""
    req = msg.get("req")
    try:
        if state.sim_ws is None:
            raise commands.CommandError("aucune simulation connectée")
        if msg.get("type") == "command":
            action, family = commands.validate(msg.get("action"))
            out = {"type": "command", "action": action}
            if state.current_run is not None:
                state.db.add_command(state.current_run, state.last_t, "operateur", action)
        else:
            out = commands.validate_radio(msg)
        await state.sim_ws.send_text(_dump(out))
        state.hub.send_to(ws, {"type": "ack", "req": req, "ok": True})
    except commands.CommandError as exc:
        state.hub.send_to(ws, {"type": "ack", "req": req, "ok": False, "error": str(exc)})


@app.websocket("/dashboard")
async def dashboard_socket(ws: WebSocket) -> None:
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    state.hub.clients[ws] = q
    await ws.send_text(_dump(state.hello()))
    await send_video_config()   # premier dashboard : Godot commence les vignettes

    async def sender() -> None:
        while True:
            await ws.send_text(await q.get())

    task = asyncio.create_task(sender())
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("type") in ("command", "radio"):
                await _operator(ws, msg)
    except WebSocketDisconnect:
        pass
    finally:
        task.cancel()
        state.hub.clients.pop(ws, None)
        await send_video_config()


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/config", include_in_schema=False)
def api_config() -> dict:
    # Clé Google Maps Platform (Map Tiles API) : utilisée par le navigateur pour les tuiles satellite 2D et
    # les tuiles 3D photoréalistes. Restreinte côté Google aux pages http://127.0.0.1:8765/* et localhost.
    return {"google_maps_key": _env_value("GOOGLE_MAPS_API_KEY")}


class FreshStatic(StaticFiles):
    """Fichiers statiques toujours revalidés (ETag) : une mise à jour est visible sans vider le cache du navigateur."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", FreshStatic(directory=STATIC_DIR), name="static")


@app.get("/captures/{folder}/{name}", include_in_schema=False)
def capture_file(folder: str, name: str) -> FileResponse:
    """Images capturées (dossier suivant l'emplacement de la base, option --db)."""
    base = settings.captures_dir.resolve()
    p = (base / folder / name).resolve()
    if base not in p.parents or not p.is_file():
        raise HTTPException(404, "capture inconnue")
    return FileResponse(p, media_type="image/jpeg")


# ======================================================================= vidéo

@app.get("/video/{drone}", include_in_schema=False)
async def video_stream(drone: str) -> StreamingResponse:
    """Flux MJPEG de la caméra d'un drone (à mettre dans une balise <img>)."""
    return StreamingResponse(state.video.mjpeg(drone), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@app.get("/api/video/{drone}.jpg", include_in_schema=False)
async def video_last(drone: str) -> Response:
    f = state.video.frames.get(drone)
    if f is None:
        raise HTTPException(404, f"pas encore d'image de {drone}")
    return Response(f.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/video")
async def video_index() -> dict:
    """Dernière image connue de chaque drone (en-tête : heure, position, mode, taille)."""
    now = time.time()
    return {"focus": state.video.focus(),
            "drones": {d: {**f.head, "age_s": round(now - f.received, 2), "bytes": len(f.jpeg)}
                       for d, f in state.video.frames.items()}}


@app.post("/api/video/{drone}/capture")
async def video_capture(drone: str) -> dict:
    """Enregistre la dernière image du drone (fichier + base) : bouton « Capture » du dashboard."""
    f = state.video.frames.get(drone)
    if f is None:
        raise HTTPException(404, f"pas encore d'image de {drone}")
    run = state.current_run or 0
    folder = settings.captures_dir / f"run_{run}"
    folder.mkdir(parents=True, exist_ok=True)
    t = float(f.head.get("t", state.last_t))
    name = f"{drone}_{t:08.1f}s_{f.head.get('mode', 'visible')}.jpg".replace(" ", "")
    (folder / name).write_bytes(f.jpeg)
    url = f"/captures/run_{run}/{name}"
    if state.current_run is not None:
        state.db.add_image(state.current_run, t, drone, url, "capture", f.head)
    return {"url": url, "drone": drone, "t": t, "mode": f.head.get("mode")}


# ======================================================================= API REST

def _row(r) -> dict:
    d = dict(r)
    for k in list(d):
        if k.endswith("_json"):
            v = d.pop(k)
            d[k[:-5]] = json.loads(v) if v else None
    return d


def _check_run(conn, run_id: int) -> None:
    if not conn.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
        raise HTTPException(404, f"simulation {run_id} inconnue")


@app.get("/api/status")
def api_status() -> dict:
    return state.status()


@app.get("/api/coverage/export")
def api_coverage_export() -> Response:
    """Dernier export du plan de surveillance pour QGroundControl : une mission .plan par drone et par sortie (.zip)."""
    exp = state.live.coverage_export
    if exp is None:
        raise HTTPException(404, "aucun plan exporté : calculez un plan puis « Exporter pour QGroundControl »")
    name, data = exp
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@app.get("/api/live")
def api_live() -> dict:
    """Dernier état temps réel de la simulation (unités, victimes, monde, statistiques vidéo)."""
    return state.live.telemetry or {}


@app.get("/api/maps/{seed}.png", include_in_schema=False)
def api_map_png(seed: int) -> FileResponse:
    p = settings.maps_dir / f"{seed}.png"
    if not p.exists():
        raise HTTPException(404, f"pas de carte pour la graine {seed}")
    return FileResponse(p, media_type="image/png")


@app.get("/api/maps/{seed}")
def api_map(seed: int) -> dict:
    p = settings.maps_dir / f"{seed}.json"
    if not p.exists():
        raise HTTPException(404, f"pas de carte pour la graine {seed}")
    return {"seed": seed, "image": f"/api/maps/{seed}.png", "meta": json.loads(p.read_text(encoding="utf-8"))}


@app.get("/api/runs")
def api_runs(limit: int = Query(50, ge=1, le=1000), summary: bool = False) -> list[dict]:
    """Simulations enregistrées, la plus récente d'abord ; summary=true ajoute les indicateurs du bilan."""
    with dbmod.reader(settings.db_path) as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT r.id, r.uid, r.started_at, r.ended_at, r.end_reason, r.seed, r.scenario,
                      r.last_sim_time,
                      (SELECT COUNT(*) FROM events e WHERE e.run_id = r.id) AS events,
                      (SELECT COUNT(*) FROM messages m WHERE m.run_id = r.id) AS messages,
                      (SELECT COUNT(DISTINCT sim_time) FROM telemetry t WHERE t.run_id = r.id) AS samples
               FROM runs r ORDER BY r.id DESC LIMIT ?""",
            (limit,),
        )]
        for r in rows:
            r["live"] = r["id"] == state.current_run
            if summary:
                s = history.stats(conn, r["id"], settings.maps_dir)
                r["summary"] = s["summary"] if s else None
                r["decision"] = s["run"]["decision"] if s else None
                r["events_source"] = s["run"]["events_source"] if s else None
    return rows


# ----------------------------------------------------------------------- historique (lot F)

def _json_gz(obj, request: Request) -> Response:
    """Réponse JSON compressée si le navigateur l'accepte (replay : plusieurs Mo de positions)."""
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if "gzip" in request.headers.get("accept-encoding", "") and len(body) > 4096:
        return Response(gzip.compress(body, 5), media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(body, media_type="application/json")


@app.get("/history", include_in_schema=False)
def history_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "history.html")


# ======================================================================= règles de la simulation

@app.get("/regles", include_in_schema=False)
def rules_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "rules.html")


@app.get("/api/rules")
def api_rules() -> dict:
    """Règles en vigueur dans la simulation connectée (texte JSON)."""
    return {"sim_connected": state.sim_connected, "run_id": state.current_run, "text": state.live.rules_text}


@app.post("/api/rules")
async def api_rules_set(request: Request) -> dict:
    """Nouvelles règles : vérifiées, envoyées à la simulation, appliquées et enregistrées par elle."""
    body = await request.body()
    if len(body) > 300_000:
        raise HTTPException(413, "règles trop volumineuses")
    try:
        text = json.loads(body).get("text")
        data = json.loads(text)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(400, f"JSON invalide : {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise HTTPException(400, 'le texte doit être un objet { "rules": [ ... ] }')
    if state.sim_ws is None:
        raise HTTPException(409, "aucune simulation connectée")
    state.rules_req += 1
    req = state.rules_req
    fut = asyncio.get_running_loop().create_future()
    state.rules_waiters[req] = fut
    await state.sim_ws.send_text(_dump({"type": "rules", "text": text, "save": True, "req": req}))
    try:
        ack = await asyncio.wait_for(fut, timeout=5.0)
    except asyncio.TimeoutError as exc:
        state.rules_waiters.pop(req, None)
        raise HTTPException(504, "la simulation n'a pas répondu") from exc
    if ack.get("ok"):
        state.live.rules_text = text
        if state.current_run is not None:
            state.db.add_command(state.current_run, state.last_t, "operateur", {"type": "rules", "count": ack.get("count")})
    return {"ok": bool(ack.get("ok")), "error": ack.get("error"), "count": ack.get("count")}


# ======================================================================= monde réel (paquets monde)

WORLD_DIR = Path(__file__).resolve().parent.parent / "data" / "world"


@app.get("/monde", include_in_schema=False)
def world_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "world.html")


BILANS_DIR = Path(__file__).resolve().parent.parent / "data" / "bilans"


@app.get("/bilan", include_in_schema=False)
def bilan_page() -> FileResponse:
    """Bilan des simulations : campagnes comparatives (tools/campagne.py) et simulations en direct."""
    return FileResponse(STATIC_DIR / "bilan.html")


@app.get("/api/bilans")
def api_bilans() -> list[dict]:
    out = []
    for p in sorted(BILANS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        item = {"fichier": p.name, "type": d.get("type"), "date": d.get("date"), "nom": d.get("nom") or d.get("scenario")}
        if d.get("type") == "campagne":
            item.update(variantes=len(d.get("variantes", [])), graines=len(d.get("graines", [])), duree_min=d.get("duree_min"))
        else:
            item.update(duree_min=d.get("duree_simulee_min"), graine=d.get("graine"))
        out.append(item)
    return out


@app.get("/api/bilans/{name}")
def api_bilan(name: str) -> FileResponse:
    p = (BILANS_DIR / name).resolve()
    if p.parent != BILANS_DIR.resolve() or p.suffix != ".json" or not p.is_file():
        raise HTTPException(404, "bilan inconnu")
    return FileResponse(p, media_type="application/json")


@app.get("/vue3d", include_in_schema=False)
def view3d_page() -> FileResponse:
    """Vue monde 3D (CesiumJS) de la simulation géoréférencée."""
    return FileResponse(STATIC_DIR / "view3d.html")


@app.get("/api/world")
def api_worlds() -> list[str]:
    """Zones disponibles (paquets monde construits par tools/build_worldpack.py)."""
    return sorted(p.parent.name for p in WORLD_DIR.glob("*/meta.json"))


@app.get("/api/world/{zone}/{path:path}", include_in_schema=False)
def api_world_file(zone: str, path: str) -> FileResponse:
    base = (WORLD_DIR / zone).resolve()
    p = (base / path).resolve()
    if WORLD_DIR.resolve() not in base.parents or base not in p.parents or not p.is_file() or "_cache" in p.parts:
        raise HTTPException(404, "fichier inconnu")
    media = "application/geo+json" if p.suffix == ".geojson" else None
    if p.suffix == ".bin":
        media = "application/octet-stream"
    return FileResponse(p, media_type=media)


@app.get("/api/runs/{run_id}/stats")
def api_run_stats(run_id: int) -> dict:
    """Bilan d'une simulation : feu, secours, braconnage, drones, vision, communications, météo."""
    with dbmod.reader(settings.db_path) as conn:
        s = history.stats(conn, run_id, settings.maps_dir)
    if s is None:
        raise HTTPException(404, f"simulation {run_id} inconnue")
    return s


@app.get("/api/runs/{run_id}/series")
def api_run_series(run_id: int, request: Request, points: int = Query(1500, ge=50, le=20000)) -> Response:
    """Courbes de l'état du monde (une valeur par échantillon, sous-échantillonnées à « points »)."""
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return _json_gz(history.series(conn, run_id, points), request)


@app.get("/api/runs/{run_id}/replay")
def api_replay_index(run_id: int, request: Request) -> Response:
    """Replay : bornes, couche feu, événements, messages, journal, images (les positions : /replay/chunk)."""
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return _json_gz(history.replay_index(conn, run_id), request)


@app.get("/api/runs/{run_id}/replay/chunk")
def api_replay_chunk(run_id: int, request: Request, t0: float = 0.0, t1: float = 300.0) -> Response:
    if t1 < t0 or t1 - t0 > 1800:
        raise HTTPException(400, "tranche invalide (30 min au plus)")
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return _json_gz(history.replay_chunk(conn, run_id, t0, t1), request)


def _ids(ids: str) -> list[int]:
    try:
        out = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "ids attendus : 1,2,3") from None
    if not 1 <= len(out) <= 8:
        raise HTTPException(400, "de 1 à 8 simulations")
    return out


@app.get("/api/compare")
def api_compare(ids: str) -> dict:
    """Indicateurs de plusieurs simulations côte à côte (?ids=3,5,8)."""
    with dbmod.reader(settings.db_path) as conn:
        return history.compare(conn, _ids(ids), settings.maps_dir)


@app.get("/api/compare.csv")
def api_compare_csv(ids: str) -> Response:
    with dbmod.reader(settings.db_path) as conn:
        text = history.compare_csv(history.compare(conn, _ids(ids), settings.maps_dir))
    name = "comparaison_" + "-".join(str(i) for i in _ids(ids)) + ".csv"
    return Response(text.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/runs/{run_id}/export.zip")
def api_export(run_id: int) -> Response:
    """Toutes les données d'une simulation : bilan JSON, indicateurs CSV, une table CSV par type."""
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        data = history.export_zip(conn, run_id, settings.maps_dir)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="simulation_{run_id}.zip"'})


@app.delete("/api/runs/{run_id}")
async def api_delete_run(run_id: int) -> dict:
    """Supprime une simulation terminée (données et images capturées). Irréversible."""
    if run_id == state.current_run:
        raise HTTPException(409, "simulation en cours : arrêtez-la avant de la supprimer")
    if not state.db.delete_run(run_id):
        raise HTTPException(404, f"simulation {run_id} inconnue")
    history.forget(run_id)
    folder = settings.captures_dir / f"run_{run_id}"
    if folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)
    return {"deleted": run_id}


@app.get("/api/runs/{run_id}")
def api_run(run_id: int) -> dict:
    with dbmod.reader(settings.db_path) as conn:
        r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            raise HTTPException(404, f"simulation {run_id} inconnue")
        run = _row(r)
        run["event_counts"] = {
            x["name"]: x["n"] for x in conn.execute(
                "SELECT name, COUNT(*) AS n FROM events WHERE run_id=? GROUP BY name ORDER BY n DESC", (run_id,))
        }
        run["units"] = [dict(x) for x in conn.execute(
            """SELECT unit_id, kind, role, COUNT(*) AS samples, MIN(sim_time) AS first_t, MAX(sim_time) AS last_t
               FROM telemetry WHERE run_id=? GROUP BY unit_id ORDER BY kind, unit_id""", (run_id,))]
        for key, table in (("log_count", "logs"), ("command_count", "commands"), ("message_count", "messages"),
                           ("fire_change_count", "fire_changes")):
            run[key] = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id=?", (run_id,)).fetchone()[0]
    return run


@app.get("/api/runs/{run_id}/events")
def api_events(run_id: int, name: str | None = None, since: float = 0.0,
               with_world: bool = False, limit: int = Query(500, ge=1, le=10000)) -> list[dict]:
    cols = "id, sim_time, name, data_json" + (", world_json" if with_world else "")
    sql = f"SELECT {cols} FROM events WHERE run_id=? AND sim_time>=?"
    args: list = [run_id, since]
    if name:
        sql += " AND name=?"
        args.append(name)
    sql += " ORDER BY sim_time, id LIMIT ?"
    args.append(limit)
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return [_row(r) for r in conn.execute(sql, args)]


@app.get("/api/runs/{run_id}/logs")
def api_logs(run_id: int, since: float = 0.0, limit: int = Query(500, ge=1, le=10000)) -> list[dict]:
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return [dict(r) for r in conn.execute(
            "SELECT sim_time, level, text FROM logs WHERE run_id=? AND sim_time>=? ORDER BY sim_time, id LIMIT ?",
            (run_id, since, limit))]


@app.get("/api/runs/{run_id}/messages")
def api_messages(run_id: int, service: str | None = None, since: float = 0.0,
                 limit: int = Query(500, ge=1, le=10000)) -> list[dict]:
    sql = ("SELECT sim_time, sender, recipient, service, priority, text, operator, extra_json "
           "FROM messages WHERE run_id=? AND sim_time>=?")
    args: list = [run_id, since]
    if service:
        sql += " AND service=?"
        args.append(service)
    sql += " ORDER BY sim_time, id LIMIT ?"
    args.append(limit)
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return [_row(r) for r in conn.execute(sql, args)]


@app.get("/api/runs/{run_id}/telemetry")
def api_telemetry(run_id: int, unit: str | None = None, t0: float = 0.0, t1: float = 1e12,
                  limit: int = Query(5000, ge=1, le=100000)) -> list[dict]:
    sql = "SELECT * FROM telemetry WHERE run_id=? AND sim_time BETWEEN ? AND ?"
    args: list = [run_id, t0, t1]
    if unit:
        sql += " AND unit_id=?"
        args.append(unit)
    sql += " ORDER BY sim_time, unit_id LIMIT ?"
    args.append(limit)
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        out = []
        for r in conn.execute(sql, args):
            d = _row(r)
            d.pop("run_id", None)
            out.append(d)
        return out


@app.get("/api/runs/{run_id}/casualties")
def api_casualties(run_id: int) -> list[dict]:
    """Victimes de la simulation, avec les délais de la chaîne de secours (en secondes simulées)."""
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        out = []
        for r in conn.execute("SELECT * FROM casualties WHERE run_id=? ORDER BY t_injured", (run_id,)):
            d = dict(r)
            d.pop("run_id", None)
            ti = d.get("t_injured")
            for key, col in (("delai_alerte", "t_reported"), ("delai_arrivee", "t_on_scene"), ("delai_admission", "t_admitted")):
                d[key] = round(d[col] - ti, 1) if d.get(col) is not None and ti is not None else None
            out.append(d)
        return out


@app.get("/api/dataset")
def api_dataset() -> dict:
    """État de l'enregistrement du jeu de données synthétique (lot E2)."""
    return state.vision.dataset_status()


@app.post("/api/dataset")
async def api_dataset_control(body: dict) -> dict:
    """{"action": "start", "name": "synthetique", "every": 2} ou {"action": "stop"} :
    chaque image reçue est enregistrée avec ses annotations exactes (format YOLO)."""
    action = body.get("action")
    if action == "start":
        name = "".join(ch for ch in str(body.get("name") or "synthetique") if ch.isalnum() or ch in "-_") or "synthetique"
        state.vision.dataset_start(settings.dataset_root, name, int(body.get("every") or 1),
                                   float(body.get("empty_keep", 1.0)))
    elif action == "stop":
        state.vision.dataset_stop()
    else:
        raise HTTPException(400, "action attendue : start ou stop")
    return state.vision.dataset_status()


@app.get("/api/runs/{run_id}/detections")
def api_detections(run_id: int, cls: str | None = None, limit: int = Query(1000, ge=1, le=100000)) -> list[dict]:
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='detections'").fetchone():
            return []
        sql = "SELECT * FROM detections WHERE run_id=?"
        args: list = [run_id]
        if cls:
            sql += " AND cls=?"
            args.append(cls)
        sql += " ORDER BY sim_time LIMIT ?"
        args.append(limit)
        return [{k: v for k, v in _row(r).items() if k != "run_id"} for r in conn.execute(sql, args)]


@app.get("/api/runs/{run_id}/images")
def api_images(run_id: int) -> list[dict]:
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='images'").fetchone():
            return []
        return [_row(r) for r in conn.execute(
            "SELECT sim_time, drone, url, kind, mode, x, y, z, heading, pitch FROM images WHERE run_id=? ORDER BY sim_time",
            (run_id,))]


@app.get("/api/runs/{run_id}/commands")
def api_commands(run_id: int, limit: int = Query(500, ge=1, le=10000)) -> list[dict]:
    with dbmod.reader(settings.db_path) as conn:
        _check_run(conn, run_id)
        return [_row(r) for r in conn.execute(
            "SELECT sim_time, source, action_json FROM commands WHERE run_id=? ORDER BY sim_time, id LIMIT ?",
            (run_id, limit))]
