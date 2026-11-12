"""Logique de décision externe (mode « décideur » du serveur).

En mode « observateur » (par défaut) le serveur n'envoie AUCUN ordre : ce sont les règles
locales de Godot (data/rules.json) qui décident, le serveur ne fait qu'enregistrer.

En mode « décideur » :
  - si la variable d'environnement N8N_WEBHOOK_URL est définie, chaque événement est envoyé
    au webhook n8n, qui répond {"actions": [...]} ;
  - sinon, la logique Python d'exemple `local_policy` ci-dessous décide.
Pensez alors à décocher « Règles locales actives » dans l'éditeur en jeu, pour que seule
cette logique décide.

Le webhook n8n reçoit :
    {"type": "event", "name": "fire_detected", "t": 12.5, "data": {...}, "world": {...}}
et doit répondre (nœud « Respond to Webhook ») :
    {"actions": [ {"type": "dispatch", "role": "action", "count": 2, "target": "event.position"} ]}
Les actions ont exactement le même format que dans data/rules.json.
"""
from __future__ import annotations

import asyncio
import json
import os
import urllib.request

N8N_URL = os.environ.get("N8N_WEBHOOK_URL", "")


def source_name() -> str:
    return "n8n" if N8N_URL else "politique"


def post_to_n8n(payload: dict) -> dict:
    req = urllib.request.Request(
        N8N_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read().decode("utf-8") or "{}"
    data = json.loads(body)
    if isinstance(data, list):  # n8n renvoie parfois une liste d'items
        data = data[0] if data else {}
    return data if isinstance(data, dict) else {}


def local_policy(msg: dict) -> list:
    """Exemple de logique externe en Python (utilisée si N8N_WEBHOOK_URL n'est pas défini)."""
    name, data, world = msg["name"], msg.get("data", {}), msg.get("world", {})
    if name == "simulation_started":
        return [{"type": "patrol", "drone": "surveillance"}]
    if name == "fire_detected":
        n = 3 if data.get("intensity", 0) > 3 or world.get("wind_speed", 0) > 6 else 1
        return [
            {"type": "log", "message": f"[Python] feu détecté, envoi de {n} drone(s)", "level": "rule"},
            {"type": "dispatch", "role": "action", "count": n, "target": "event.position"},
            {"type": "observe", "drone": "event.drone_id", "target": "event.position"},
        ]
    if name == "fire_report" and data.get("intensity", 0) > 20 and world.get("available_action_drones", 0) > 0:
        return [{"type": "dispatch", "role": "action", "count": 1, "target": "event.position"}]
    if name == "tank_empty":
        return [{"type": "refill", "drone": "event.drone_id"}]
    if name in ("refill_done", "drone_ready") and data.get("role") == "action":
        if world.get("fire_active"):
            return [{"type": "fight", "drone": "event.drone_id", "target": "world.fire_position"}]
        return [{"type": "return_base", "drone": "event.drone_id"}]
    if name == "battery_low":
        return [{"type": "return_base", "drone": "event.drone_id"}]
    if name == "fire_extinguished":
        acts = [{"type": "return_base", "drone": "role:action"}]
        if world.get("observing_drones", 0) > 0:
            acts.append({"type": "patrol", "drone": "state:OBSERVE"})
        return acts
    return []


async def decide(msg: dict) -> list:
    """Actions à renvoyer à la simulation pour cet événement."""
    if not N8N_URL:
        return local_policy(msg)
    try:
        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(None, post_to_n8n, msg)
        actions = resp.get("actions", [])
        return actions if isinstance(actions, list) else []
    except Exception as exc:  # noqa: BLE001 — n8n indisponible : on n'interrompt pas la simulation
        print("  ! erreur n8n :", exc)
        return []
