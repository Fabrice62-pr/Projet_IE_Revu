# Plan — Simulation géoréférencée de la forêt d'Ifrane (Maroc)

Objectif : faire de la **carte réelle le monde de la simulation**. La flotte devient une flotte de
**drones réels low-cost à IA embarquée**, modélisés à partir de composants du commerce, en vue d'un
**prototype physique à terme** (priorité actuelle : la simulation).

## 1. Décisions prises

| Sujet | Décision |
|---|---|
| Moteur | Nouveau moteur de simulation **Python sans affichage** (`sim/`). Godot sort de la boucle ; son code reste dans le dépôt, il pourra revenir comme vue 3D supplémentaire. |
| Vues | **Vue monde 3D** (CesiumJS : imagerie satellite sur le vrai relief) + **dashboard 2D** (Leaflet, celui d'aujourd'hui, passé en coordonnées géographiques). Les deux lisent le même état. |
| Zone | Forêt d'Ifrane (Moyen Atlas). Emprise à valider en phase 0 (proposition au §3). |
| Drones d'action | Rôles réalistes : confirmation, **boules extinctrices (~1,3 kg)**, relais radio, guidage des secours. Plus de largage d'eau. |
| Cible | Simulation d'abord ; conception compatible **MAVLink / ArduPilot** pour brancher plus tard SITL puis le vrai drone. |
| Acteurs annexes | Conservés (pompiers, ambulances, police, gardes forestiers, bûcherons, braconniers, visiteurs des parcs, circulation), déplacés sur le **réseau routier OSM réel**. |

## 2. Architecture

```
                         ┌──────────────────────────────┐
  data/world/ifrane/ ──> │  sim/  moteur Python         │  même protocole que le pont Godot
  (paquet monde)         │  monde · feu · drones ·      │ ── WebSocket /sim ──┐
  data/drones/*.json ──> │  capteurs · acteurs · règles │                     │
                         └──────────────────────────────┘                     v
                                                              ┌─────────────────────────────┐
                                                              │ server/  (FastAPI existant) │
                                                              │ base SQLite, historique,    │
                                                              │ ordres, analyses            │
                                                              └──────┬───────────────┬──────┘
                                                                     │               │
                                                       Dashboard 2D (Leaflet)   Vue monde 3D (CesiumJS)
                                                       commander                voir
```

- Le moteur tourne dans **un processus séparé** et parle au serveur avec **le même protocole**
  que `external_bridge.gd` (`run_start`, `map`, `event`, `log`, `radio`, `telemetry`, `run_end`),
  enrichi de coordonnées géographiques. Le serveur, la base, l'historique et le rejeu sont donc
  réutilisés presque tels quels, et Godot reste rebranchable.
- **Repère (décidé en phase 1)** : grille régulière en latitude / longitude (cellules de ~30 m) et
  repère local métrique **identique à celui de Godot** : x vers l'Est, z vers le Sud, origine au
  centre d'Ifrane, y = altitude. La conversion (projection équirectangulaire locale, écart < 0,3 %
  sur la zone) est publiée dans la carte (`meta.geo`) : le serveur, la base, l'historique et les
  ordres de l'opérateur fonctionnent sans changement, et le dashboard affiche la carte réelle.
  (UTM avait été envisagé : sa grille est tournée de ~1,2° par rapport aux méridiens à Ifrane,
  ce qui décale les calques de plus de 200 m en bord de zone sur une carte Leaflet.)
- Pas de temps fixe (0,1 s simulé), pause, vitesse ×0,5 à ×8, graine aléatoire pour la reproductibilité.

### Arborescence prévue

```
tools/build_worldpack.py      télécharge et prétraite les données géographiques (une fois)
data/world/ifrane/            paquet monde : meta.json, dem.npy, fuel.npy, osm/*.geojson, places.json
data/drones/*.json            fiches techniques des modèles de drones
sim/
  engine.py                   boucle principale, horloge, vitesse, pause, graine
  bridge.py                   client WebSocket vers server/ (protocole existant)
  geo.py                      conversions WGS84 <-> UTM, échantillonnage du relief, ligne de vue
  world/worldpack.py          chargement du paquet monde
  world/fire.py               automate cellulaire 30 m : combustible, vent, pente, humidité
  world/weather.py            vent, température, humidité, jour/nuit ; option météo réelle (Open-Meteo)
  world/roads.py              graphe routier OSM, plus courts chemins
  drones/physics.py           cinématique, batterie, densité de l'air, vent
  drones/sensors.py           modèles de capteurs (thermique, caméra, lidar, gaz, GPS)
  drones/autopilot.py         interface type MAVLink : GOTO, LOITER, RTL, LAND, ORBIT, DROP
  drones/onboard.py           « IA embarquée » : comportement autonome, perte de liaison
  comms.py                    LoRa / télémétrie : portée, masquage par le relief, relais
  actors/                     pompiers, ambulances, police, gardes, bûcherons, braconniers, visiteurs, circulation
  orchestrator.py             moteur de règles (même format que data/rules.json)
server/static/                dashboard 2D (Leaflet géographique) + nouvelle page vue monde (CesiumJS)
```

Les dépendances (`rasterio`, `pyproj`, `shapely`) ne servent qu'à la construction du paquet monde.
À l'exécution, le moteur n'utilise que `numpy` et `pyproj`.

## 3. Données géographiques (gratuites)

| Donnée | Source | Usage |
|---|---|---|
| Relief | **Copernicus GLO-30** (30 m), tuile `N33_00_W006_00` (bucket AWS public `copernicus-dem-30m`) | altitude sol, AGL des drones, pente (feu), ligne de vue (radio, capteurs), ombrage |
| Occupation du sol | **ESA WorldCover 2021** (10 m), tuile `N33W006` | carte du combustible (forêt, maquis, prairie, culture, bâti, eau) |
| Vecteurs | **OpenStreetMap** via Overpass | routes et pistes, bâtiments, eau, forêts, lieux (caserne, hôpital, gendarmerie, parcs) |
| Fonds de carte | OSM, OpenTopoMap, imagerie satellite (licence à vérifier) | affichage seulement, avec un cache local des tuiles |
| Météo réelle (option) | **Open-Meteo** (sans clé) | vent, température et humidité du jour à Ifrane |

**Emprise proposée** (à valider sur la carte en phase 0) : environ **22 × 22 km**, de 33,45° N à
33,66° N et de 5,22° O à 4,98° O. Elle couvre la ville d'Ifrane (~33,53° N, 5,11° O, ~1 650 m),
les cédraies au sud, Michlifen et la zone de Dayet Aoua (point d'eau). Avec une grille de 30 m, cela
fait environ 730 × 730 cellules, ce que numpy traite sans difficulté.

## 4. Flotte de drones réels low-cost

Les prix sont indicatifs et à vérifier. Chaque modèle devient une fiche dans `data/drones/`.

| Rôle | Plateforme | Électronique | Capteurs | Perfs (niveau de la mer) | Coût |
|---|---|---|---|---|---|
| **Sentinelle** (patrouille longue) | Aile volante ou avion en mousse, ~2 m d'envergure, ~2,5 kg | Matek F405-Wing (ArduPlane), Pi Zero 2 W | Pi Camera 3, MLX90640 (55°), GPS M10 | 15–18 m/s, 60–90 min | ~400 € |
| **Éclaireur** (confirmation) | Quadricoptère F450, 2216 920 KV, hélices 10", 4S 5 Ah, ~1,5 kg | Pixhawk 2.4.8, Raspberry Pi 5 + Hailo-8L | MLX90640, Pi Camera 3, TF-Luna, BME680, GPS M10 | 10–12 m/s, 18–22 min | ~650 € |
| **Relais** (communications) | Quadricoptère F450 | Pixhawk, ESP32 + LoRa SX1276 | GPS | stationnaire 20 min | ~350 € |
| **Largueur** (attaque d'un départ de feu) | Hexacoptère 680 mm, 6S 10 Ah, ~4 kg + charge | Pixhawk, Pi 5 + Hailo-8L, servo de largage | MLX90640, TF-Luna, GPS | 8–10 m/s, 12–15 min, 1 boule de ~1,3 kg | ~900 € |

Flotte de départ proposée : 2 Sentinelles, 4 Éclaireurs, 2 Relais, 3 Largueurs, rattachés à une
base drones à Ifrane (et éventuellement à une base avancée).

### Ce qui est modélisé fidèlement

- **Altitude d'Ifrane** : densité de l'air ~1,04 kg/m³ au lieu de 1,225. La poussée maximale baisse
  et la puissance de vol stationnaire augmente, donc l'autonomie diminue.
- **Froid** : la capacité de la LiPo baisse sous 10 °C (neige en hiver à Ifrane).
- **Vent** : limite de vol par modèle, dérive, consommation accrue face au vent.
- **Plafond** : 120 m au-dessus du sol, suivi du relief à partir du modèle de terrain.
- **Capteurs réels** : champ de vision, résolution et taille au sol d'un pixel selon l'altitude.
  Exemple : un MLX90640 à 55° volant à 120 m couvre ~125 m au sol, soit ~4 m par pixel. Un départ de
  feu est détecté si l'élévation de température du pixel mixte dépasse le seuil (fraction occupée × ΔT).
- **Image thermique simulée** : la matrice 32×24 est vraiment calculée à partir de la grille de feu
  et de la température du sol. Le dashboard l'affiche à la place du flux caméra Godot.
- **Portées honnêtes** : ultrason ≤ 5 m et lidar TF-Luna ≤ 8 m (atterrissage et largage
  seulement), capteurs de gaz BME680 au contact du panache.
- **Radio** : portée LoRa de quelques km **en ligne de vue**, masquage par le relief calculé sur le
  modèle de terrain. Derrière une crête, il faut un relais : c'est le rôle du drone Relais.
- **Autonomie embarquée** : sur perte de liaison, le drone termine sa tâche courante puis rentre
  (RTL), comme un failsafe ArduPilot. Il retourne aussi seul à sa base quand sa batterie est faible.

### Vision et IA

Il n'y a plus d'images rendues en 3D. La détection RGB est un modèle probabiliste (distance, taille,
fumée, lumière, météo) qui produit les mêmes événements `vision_*` qu'aujourd'hui. Pour le prototype,
le modèle YOLO sera entraîné sur des jeux de données réels (**FLAME** : images aériennes de feux de
forêt en visible et thermique ; **D-Fire**), en plus des captures synthétiques déjà produites, puis
exporté pour le Hailo-8L.

## 5. Feu de forêt

Automate cellulaire sur la grille de 30 m alignée sur le relief :
- combustible issu de WorldCover (cédraie et chênaie, maquis, prairie, non combustible) ;
- vent (direction et force), **pente** (le feu accélère en montée), humidité du combustible, pluie et neige ;
- brandons (sautes de feu sous vent fort), foudre ;
- effets des moyens : boule extinctrice (petite zone éteinte), pompiers (ligne d'arrêt le long des pistes).

## 6. Les deux vues

**Dashboard 2D (Leaflet)**
- Passage de `CRS.Simple` au repère géographique standard, avec fonds OSM, topographique et satellite.
- Couches : ombrage du relief, combustible, front de feu, drones (cap et empreinte du capteur),
  couverture déjà patrouillée, portée radio, routes et unités au sol, points d'eau, zones interdites.
- Les panneaux actuels (journal, radio, ordres, règles, historique, rejeu) sont conservés.

**Vue monde 3D (CesiumJS)**
- Imagerie satellite drapée sur le relief, modèles glTF des drones à leur altitude réelle, trajectoires 3D.
- Front de feu au sol, panache de fumée, caméra de poursuite sur un drone.

## 7. Phasage

| Phase | Contenu | Résultat visible |
|---|---|---|
| **0. Paquet monde** ✅ | `build_worldpack.py` : relief, combustible, OSM, lieux ; validation de l'emprise | Ifrane réelle affichée dans Leaflet (ombrage, forêt, routes) |
| **1. Moteur et carte réelle** ✅ | `sim/engine.py`, `bridge.py`, météo, feu sur grille réelle, dashboard en coordonnées géographiques | Un feu se propage sur la vraie carte, en direct dans le dashboard |
| **2. Drones réels** ✅ | fiches `data/drones`, physique, batterie, capteurs, autopilote type MAVLink, comportement embarqué, radio | La flotte patrouille, détecte, confirme et largue, avec des contraintes réalistes |
| **3. Orchestrateur** ✅ | portage du moteur de règles, règles adaptées aux nouveaux rôles (`drop_ball`, `relay`, `confirm`…) | Les règles JSON pilotent la flotte comme aujourd'hui |
| **4. Vue monde 3D** ✅ | page CesiumJS synchronisée | Suivi des drones en 3D sur le vrai relief |
| **5. Acteurs annexes** ✅ (5a : pompiers, gardes, police, base avancée ; 5b : visiteurs, victimes, ambulances, bûcherons, braconniers, circulation) | pompiers, ambulances, police, gardes, bûcherons, braconniers, visiteurs et circulation sur les routes OSM | Le monde complet d'Ifrane |
| **6. Vers le prototype** ✅ (logiciel ; SITL et matériel à valider, voir docs/PROTOTYPE.md) | pont MAVLink, ArduPilot SITL posé à Ifrane, puis matériel dans la boucle (Raspberry Pi) | Le même code tourne en simulation et sur le vrai drone |

## 8. Constats de la phase 2 (simulation)

Performances calculées (détail : `docs/DRONES.md`, généré par `tools/drone_specs.py`) :

| Rôle | Autonomie été / hiver | Rayon d'action (5 min sur zone, sans vent) |
|---|---|---|
| Sentinelle | 59 / 53 min | ~21 km |
| Éclaireur | 23 / 21 min | ~2,9 km |
| Relais | 29 / 25 min (plusieurs heures posé) | ~4,7 km |
| Largueur (2 boules) | 15 / 14 min | ~0,9 km |

- **La Sentinelle détecte, et confirme elle-même au-delà de 3 km.** La fumée est vue jusqu'à
  ~15 km ; en dehors du rayon des Éclaireurs, la Sentinelle se déroute pour confirmer en thermique.
- **Les boules extinctrices n'ont d'effet que dans les premières minutes.** Depuis une base unique,
  le délai détection → largage dépasse souvent 7 à 10 min : le feu est déjà développé.
- **Conséquences pour la suite** : base avancée mobile (véhicule transportant Éclaireurs et
  Largueurs au plus près du feu, phase 5), détection fixe complémentaire (caméras de vigie sur les
  points hauts), et engagement des pompiers dès qu'un feu est établi.
- **Relief et radio** : à 868 MHz, les patrouilles passent régulièrement derrière des crêtes. En
  patrouille, la perte de liaison n'interrompt pas la mission : les alertes sont gardées à bord et
  transmises au retour de la liaison. Pour une intervention, un Relais est déployé sur un point haut.

## 9. Points de vigilance

- **Réglementation marocaine** : l'importation et l'usage de drones sont soumis à autorisation.
  À traiter avant tout vol du prototype.
- **Licences** : attribution OSM obligatoire ; conditions de l'imagerie satellite à vérifier ;
  tuiles mises en cache, pas d'usage intensif des serveurs OSM.
- **Données hors ligne** : le paquet monde est préparé une fois puis versionné (ou retéléchargeable),
  pour que la simulation tourne sans Internet.
