"""Lancement :  python -m server  [--mode observateur|decideur] [--port 8765] [--db chemin.db]

    observateur (défaut) : enregistre la simulation, n'envoie aucun ordre
                           (les règles locales de Godot décident).
    decideur             : renvoie aussi des actions — logique Python d'exemple,
                           ou webhook n8n si N8N_WEBHOOK_URL est défini.
"""
import argparse
import sys
from pathlib import Path

import uvicorn

from .main import MODES, app, settings


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m server", description="Poste de commandement des drones")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--mode", choices=MODES, default="observateur")
    p.add_argument("--db", type=Path, default=settings.db_path, help="fichier SQLite")
    args = p.parse_args()
    # console Windows : jamais d'erreur d'encodage ; UTF-8 quand la sortie est redirigée
    if sys.stdout.isatty():
        sys.stdout.reconfigure(errors="replace")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings.mode = args.mode
    settings.db_path = args.db.resolve()
    print(f"Poste de commandement : http://{args.host}:{args.port}  (API : /docs, simulation : /sim)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", ws_max_size=16 * 1024 * 1024)


if __name__ == "__main__":
    main()
