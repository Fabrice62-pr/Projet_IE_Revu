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
- **Moteur de simulation** : `fleet.py` s'appuie sur `patrol.py` (patrouilles quadrillées, zones dessinées par
  l'opérateur), `v2v.py` (entraide entre drones) et `comms.py` (radio).
- **Poste opérateur** : le navigateur (dashboard Leaflet, vues FPV / TPV des drones et des moyens au sol, vue 3D
  Cesium, règles, historique, bilan).
- **Prototype** : drone Éclaireur F450 avec Pixhawk (ArduCopter), Raspberry Pi 5 (`onboard/`),
  caméra thermique MLX90640 et Camera Module 3 + Hailo-8L.
- **Station sol MAVLink** (QGroundControl / Mission Planner) et **ArduPilot SITL** (optionnel).
- **Services Internet** : Google Map Tiles, tuiles Esri / OSM, CDN Cesium, webhook n8n (optionnel).
- **Réseau radio de la flotte** (LoRa 868 MHz, modélisé par `sim/comms.py`) : télémétrie en étoile autour de la
  station LoRa du PC (mât de 10 m). Il y a aussi des stations dans les 6 postes de Largueurs et dans la base
  avancée mobile, reliées au PC en 4G. Seuls les Relais (antenne 5 dBi) retransmettent la télémétrie des drones
  masqués par le relief. Les 17 drones échangent aussi des messages courts entre eux (`sim/v2v.py` : balises,
  demandes d'aide, alertes), retransmis par tous, 4 sauts au plus. Les Éclaireurs et les Largueurs ont en plus
  une radio SiK pour la télémétrie MAVLink. Une note donne le bilan de liaison (seuil −123 dBm, portée
  ≈ 9,8 km en vue directe, ≈ 0,55 km derrière le relief), le comportement en cas de liaison perdue et le
  déroulement d'une demande d'aide.

## Diagramme de communication

Scénario : une Sentinelle qui quadrille sa zone voit de la fumée. Les drones s'organisent entre eux, les règles envoient
Largueurs et pompiers, puis l'opérateur dessine une zone à faire quadriller par un Éclaireur.

1. `Simulation` fait avancer la flotte : radio LoRa, quadrillage (`Patrols`), balises (`Mesh`), capteurs. `SEN-1` voit
   de la fumée : alerte F1.
2. Entraide : `SEN-1` demande une confirmation (D1) au drone libre qui arrive le plus vite. `ECL-2` vérifie lui-même sa
   batterie, accepte et part ; le PC en est informé.
3. `incident_update` déclenche la convergence : les deux Largueurs les plus proches partent en reconnaissance.
4. `ECL-2` confirme le feu. `fire_detected` déclenche le départ immédiat des pompiers (`FPT-1`).
5. et 6. F1 dépasse deux cellules : `ECL-2` demande du renfort (D2, `LAR-3` accepte). `LAR-1` et `LAR-2` passent à
   l'attaque dès la confirmation.
7. et 8. Le `Bridge` envoie les événements, la télémétrie (zones et entraide comprises) et les images au serveur. Le
   serveur les enregistre (SQLite), les fait analyser par YOLO et les diffuse au dashboard.
9. à 11. L'opérateur dessine une zone. Le serveur valide l'ordre `grid_zone`, l'enregistre et le transmet. `Patrols`
   crée la zone Z8, l'affecte à `ECL-3` et retire à Z1 les mailles communes.

Le veto du PC sur une aide (`v2v_veto`) suit le même chemin que l'ordre `grid_zone`.

## Mettre à jour l'aperçu

`apercu.html` contient une copie des deux fichiers `.mmd` (diagramme affiché et script) : après une modification, y
recopier le nouveau texte.
