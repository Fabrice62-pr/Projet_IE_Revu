# Diagrammes du projet

| Fichier | Contenu | Où le coller |
|---|---|---|
| `diagramme_implementation.puml` | Diagramme d'implémentation UML (déploiement + composants) | [planttext.com](https://www.planttext.com) ou [plantuml.com/plantuml](https://www.plantuml.com/plantuml) |
| `diagramme_communication.puml` | Diagramme de communication UML (messages numérotés) | idem |
| `diagramme_implementation.mmd` | Même diagramme d'implémentation, en Mermaid | [mermaid.live](https://mermaid.live) |
| `diagramme_communication.mmd` | Même diagramme de communication, en Mermaid | idem |
| `apercu.html` | Aperçu des deux versions Mermaid, à ouvrir dans le navigateur (zoom, export SVG) | double-clic |

Les versions **PlantUML** sont les versions UML de référence (nœuds, environnements d'exécution,
stéréotypes de liaison `<<WebSocket>>`, `<<UDP 14550>>`…). Les versions Mermaid servent à un aperçu
rapide, car Mermaid n'a pas de type « déploiement » ni « communication » natif.

## Diagramme d'implémentation

Il montre où chaque partie du logiciel s'exécute et comment les parties communiquent :

- **PC du poste de commandement** : trois processus Python, `python -m server` (FastAPI, port 8765),
  `python -m sim` (moteur de simulation) et `python -m server.analyzer` (YOLO sur GPU), plus la base
  SQLite, les dossiers `data/` et `server/data/`, et les outils hors ligne `tools/`.
- **Poste opérateur** : le navigateur (dashboard Leaflet, vue 3D Cesium, règles, historique, bilan).
- **Prototype** : drone Éclaireur F450 avec Pixhawk (ArduCopter), Raspberry Pi 5 (`onboard/`),
  caméra thermique MLX90640 et Camera Module 3 + Hailo-8L.
- **Station sol MAVLink** (QGroundControl / Mission Planner) et **ArduPilot SITL** (optionnel).
- **Services Internet** : Google Map Tiles, tuiles Esri / OSM, CDN Cesium, webhook n8n (optionnel).
- **Réseau radio de la flotte** (LoRa 868 MHz, modélisé par `sim/comms.py`) : réseau en étoile autour de la
  station LoRa du PC (mât de 10 m). Il y a aussi des stations dans les 6 postes de Largueurs et dans la base
  avancée mobile, reliées au PC en 4G. Les 17 drones ne se parlent pas entre eux : seuls les Relais (antenne
  5 dBi) retransmettent, pour les drones masqués par le relief. Les Éclaireurs et les Largueurs ont en plus
  une radio SiK pour la télémétrie MAVLink. Une note donne le bilan de liaison (seuil −123 dBm, portée
  ≈ 9,8 km en vue directe, ≈ 0,55 km derrière le relief) et le comportement en cas de liaison perdue.

## Diagramme de communication

Scénario : une Sentinelle repère un point chaud. Les règles envoient les pompiers et un Largueur,
puis l'opérateur suit l'alerte dans le dashboard et envoie un Éclaireur observer.

1. `Simulation` fait avancer la flotte : radio LoRa, rendu thermique, détection, incident confirmé.
2. L'événement `fire_detected` déclenche la règle « départ immédiat des pompiers » (`Ground`, `FPT-1`).
3. `incident_update` déclenche la règle « attaque par Largueurs » (`LAR-1` reçoit une tâche DROP).
4. et 5. Le `Bridge` envoie les événements, la télémétrie et les images au serveur. Le serveur les
   enregistre (SQLite), les fait analyser par YOLO et les diffuse au dashboard.
6. à 9. L'opérateur donne un ordre. Le serveur le valide (`commands.py`), l'enregistre et le
   transmet à la simulation, qui affecte la tâche OBSERVE à `ECL-2`.
