# Orchestrateur de drones — simulation feu de forêt (Godot 4.7)

Simulation 3D d'une flotte de 9 drones (3 de surveillance, 6 d'action) dans un monde procédural
(ville + forêt + lac). Les décisions de mission sont prises par des **règles d'automatisation
modifiables**, en JSON, éditables pendant la simulation.

## Importer le projet

1. Ouvrir Godot 4.7.x → **Importer** → sélectionner le fichier `.zip` (ou `project.godot` après extraction).
2. Laisser Godot importer (quelques secondes), puis **F5** pour lancer.

Le monde est généré par code ; le rendu réaliste utilise des **textures photo et un ciel HDRI
libres de droits (CC0, Poly Haven)** rangés dans `assets/` (≈ 60 Mo, voir `assets/CREDITS.md`).
S'ils manquent : `python tools/download_assets.py`, puis ouvrir le projet dans Godot (import automatique).

## Commandes

| Touche | Action |
|---|---|
| Clic gauche maintenu + souris | Regarder (Maj + clic gauche : allumer un feu) |
| ZQSD (AZERTY) / WASD | Se déplacer · A / E : descendre / monter · Maj : accélérer |
| Molette · Ctrl + molette | Zoom (distance de suivi, champ de vision en FPV) · vitesse de déplacement |
| Clic molette maintenu | Faire glisser la vue (caméra libre) |
| 1 à 9 · 0 | Suivre SURV-1..3 puis ACT-1..6 · caméra libre |
| V | Changer de vue : Orbite → FPV → 2e personne → Suivi intelligent |
| Panneau CAMÉRA (à droite) | Choix du drone suivi (ACT-1, ACT-2, libre) et du mode de vue |
| F | Départ de feu aléatoire |
| Maj + clic gauche | Allumer un feu à l'endroit visé |
| ← / → · ↑ / ↓ | Direction · force du vent |
| H · J | Pluie on/off · Neige on/off (avec l'intensité choisie dans le panneau MÉTÉO) |
| T | Avancer l'horloge d'une heure |
| L | Étiquettes 3D des drones et camions on/off |
| Panneau MÉTÉO (à droite) | Boutons pluie / neige, intensité (bruine, pluie, averse, orage), durée, curseurs vitesse et direction du vent, préréglages Calme / Brise / Vent fort / Tempête, heure, compression du temps (durée réelle d'une heure simulée), écart de température |
| Espace · + / - | Pause · vitesse de simulation (x0.5 à x8) |
| Tab | Éditeur de règles (Échap pour fermer) |
| N | Nouvelle carte (graine aléatoire) |
| F1 | Masquer l'aide |

## Architecture

```
scripts/
  main.gd                      assemble le monde, les drones et les systèmes
  autoload/event_bus.gd        bus d'événements global (signaux)
  autoload/game_state.gd       config, météo (pluie, neige, vent), références partagées
  autoload/weather.gd          environnement : horloge jour/nuit, soleil et lune, température, humidité
                               de l'air, rafales, intensité des précipitations, neige au sol, surfaces
                               mouillées, foudre, risque feu (paramètres : data/world_states.json)
  world/terrain.gd             terrain procédural (bruit), lac, zones
  world/city.gd                ville procédurale (rues, immeubles, parcs)
  world/forest.gd              forêt + incendie (automate cellulaire), humidité des combustibles,
                               brandons, foudre, arbres cassés / déracinés par la tempête
  world/road_network.gd        graphe routier : rues, route d'accès, pistes forestières (DFCI), pistes barrées
  world/waters.gd              plans d'eau : température de l'eau, glace, niveau du bassin DFCI, fontaines
  world/park_visitors.gd       visiteurs des parcs de loisirs (affluence, activités, évacuation en cas de feu)
  render/wind_details.gd       drapeaux, manche à air, balançoires, hamacs et fontaines animés par le vent
  world/city_life.gd           circulation automobile + piétons
  firefighters/fire_station.gd caserne : bâtiment, engagement des camions
  firefighters/fire_truck.gd   fourgon pompe-tonne (citerne, équipage, lances)
  firefighters/firefighter.gd  pompier (marche, course, attaque à la lance)
  drones/drone.gd              machine à états + vol de chaque drone
  orchestration/orchestrator.gd      moteur de règles (déclencheur → conditions → actions)
  orchestration/scenario_director.gd automatisations de la carte (chronologie)
  orchestration/external_bridge.gd   pont WebSocket vers le poste de commandement (server/)
  orchestration/map_export.gd        carte 2D du monde pour le dashboard (raster + vecteurs)
  orchestration/radio.gd             messages radio structurés PC <-> drones et services
  drones/drone_cameras.gd      caméras embarquées : rendu à la demande, JPEG, mode thermique
  drones/vision_sim.gd         vision simulée : détections, vérité terrain, événements vision_*
  render/render_layers.gd      couches de rendu (ce que voit chaque caméra)
  emergency/medical.gd         urgences : blessures, alertes, état des victimes, engagement des ambulances
  emergency/ambulance.gd       ambulance (route, approche à pied, soins, brancardage, hôpital)
  ui/hud.gd                    supervision + éditeur de règles
  camera/free_camera.gd        caméra libre / suivi
  render/atmosphere.gd         ciel jour/nuit (soleil, lune, étoiles, nuages de la photo HDRI), illumination
                               globale, brouillard, éclairs, transitions météo
  render/night_lights.gd       éclairage nocturne : lampadaires, fenêtres, phares
  render/look.gd               bibliothèque de matériaux PBR (textures assets/) et uniformes globaux
  render/vegetation.gd         modèles de pins, feuillus et palmiers, matériaux feuillage et écorce
  render/models.gd             voiture, pièces de personnage, phares
  render/shaders/*.gdshader    sol, eau, feuillage, écorce, vent dans les arbres, façades, chaussée, flammes, fumée
data/
  config.json                  paramètres (graine, drones, feu, vent, pont)
  world_states.json            catalogue des états du monde (environnement, combustibles, arbres, nuit)
  rules.json                   règles par défaut
  scenarios/feu_de_foret.json  scénario de démonstration
  scenarios/vide.json          bac à sable sans événement
server/                        poste de commandement (Python, FastAPI)
  main.py                      WebSocket /sim (Godot), /dashboard (flux en direct + ordres), API REST /api/...
  db.py                        base SQLite des simulations (schéma versionné)
  commands.py                  liste fermée des ordres acceptés depuis le dashboard (validation)
  video.py                     vidéo des caméras : dernière image par drone, flux MJPEG
  vision.py                    analyses : diffusion des boîtes, archivage, jeu de données YOLO
  dataset_director.py          génération pilotée du jeu de données synthétique
  train_yolo.py                entraînement et évaluation de YOLO
  analyzer.py                  service d'analyse YOLO (processus séparé, GPU)
  analysis.py                  lien serveur <-> service d'analyse, mesures en direct
  policy.py                    logique de décision du mode « décideur » (Python ou webhook n8n)
  inspect.py                   consultation de la base en ligne de commande
  static/                      dashboard web (HTML/CSS/JS sans compilation, Leaflet copié dans vendor/)
tools/download_assets.py       télécharge les textures / le ciel CC0 (Poly Haven)
tools/compute_sun.gd           calcule la direction du soleil du ciel HDRI -> assets/sky/sun.json
tools/build_worldpack.py       construit le paquet monde d'une zone réelle (relief, combustible, OSM)
data/world/<zone>/             paquets monde (zone.json = définition éditable de la zone)
docs/PLAN_IFRANE.md            plan de migration vers la simulation géoréférencée (forêt d'Ifrane)
```

## Monde réel (migration en cours — voir `docs/PLAN_IFRANE.md`)

La simulation migre vers une **carte réelle** : la forêt d'Ifrane (Maroc). Phase 0 : le paquet monde.

```bash
pip install -r tools/requirements-geo.txt
python tools/build_worldpack.py ifrane          # relief Copernicus 30 m, WorldCover 10 m, OpenStreetMap
python -m server                                 # puis ouvrir http://127.0.0.1:8765/monde
```

Phase 1 : le moteur Python `sim/` remplace Godot comme source du monde (feu, météo) et se connecte au
même poste de commandement, qui bascule alors sur la carte réelle.

```bash
python -m server                     # terminal 1 : poste de commandement, http://127.0.0.1:8765/
python -m sim                        # terminal 2 : simulation (data/sim/config.json), --speed 7 pour x64
```

Phase 2 : flotte de drones réels low-cost (fiches dans `data/drones/`, synthèse et coûts dans
`docs/DRONES.md`) : 2 Sentinelles (aile volante), 4 Éclaireurs (quadricoptères F450), 2 Relais LoRa,
3 Largueurs (hexacoptères à boules extinctrices). Physique de vol (densité de l'air à 1 700 m,
batterie et froid, vent), caméra thermique MLX90640 simulée (image 32 × 24 visible dans la fiche du
drone), détection de fumée, radio LoRa masquée par le relief, retours automatiques (batterie, vent,
liaison). Base drones choisie par `tools/choose_drone_base.py` (couverture radio de la forêt).

Phase 3 : les décisions de la flotte sont prises par des **règles JSON** (`data/sim/rules.json`, même
format que les règles Godot : déclencheur → conditions → actions), interprétées par `sim/orchestrator.py`.
La flotte (`sim/fleet.py`) perçoit et exécute : elle émet les événements (`incident_update`,
`fire_detected`, `fire_established`, `link_lost`, `drone_ready`…) auxquels les règles répondent par des
actions (`patrol`, `observe`, `drop`, `relay`, `end_mission`, `radio`…) avec des sélecteurs de drones
(`available:eclaireur`, `patrolling:sentinelle`, `incident:{incident}:largueur`), une vérification de
portée (`"reach": true`) et des règles de repli (`"on_none"`). Les règles se modifient pendant la
simulation : dans le fichier (relu automatiquement) ou sur la page **Règles** du poste de commandement
(`/regles` : activer / désactiver, éditer, appliquer, avec la référence des événements et actions).

Phase 4 : **vue monde 3D** (`/vue3d`, CesiumJS 1.123 chargé depuis jsdelivr, sans compte Cesium ion) :
relief du paquet monde (Copernicus 30 m), imagerie satellite Esri / plan OSM / relief hors ligne,
drones en 3D à leurs dimensions réelles (`server/static/models/*.glb`, générés par
`tools/make_drone_models.py`) orientés selon leur cap (pales au sol, disque flou en vol), base drones à l'échelle
(aire bétonnée, un plot par drone, poste de commandement, conteneur de batteries, mât radio, manche à air orientée
selon le vent) et postes de Largueurs (plot, armoire chargeur, panneau solaire, mât), traînées et trajectoires, feu drapé sur le relief,
panaches de fumée poussés par le vent, alertes, liaisons radio, éclairage solaire à l'heure simulée,
suivi d'un drone (`/vue3d?suivre=ECL-1`, ou bouton « Suivre en 3D » de la fiche du drone).

Phase 5a : **services au sol sur le réseau routier réel** (`sim/ground.py`, `sim/world/roads.py` : graphe
OSM de ~29 500 nœuds, itinéraires les plus rapides qui évitent le feu) : 3 fourgons d'incendie (citerne
4 000 L, 2 lances, 300 m de tuyaux, extinction par cellule, ravitaillement au point d'eau le plus rapide,
attente sur la piste quand le feu est hors de portée), gardes forestiers (patrouille des pistes, ils
confirment les feux qu'ils voient), police, et **base avancée mobile** (BAM : 4x4 qui transporte 2 Éclaireurs
et 2 Largueurs à 500–1 500 m d'un feu hors de portée, devient leur base et une station radio). Règles,
boutons du dashboard et vue 3D à jour. Configuration : section `services` de `data/sim/config.json`.

Phase 5b : **acteurs civils et urgences** (`sim/civil.py`) : visiteurs sur les sites réels (campings,
pique-nique, belvédères, parcs ; affluence selon l'heure), qui signalent un feu qu'ils voient (appel au
PC, position imprécise) et sont évacués quand le feu approche ; victimes (signalées par un témoin ou
repérées par un drone) et ambulances (route, approche à pied, recherche, soins, brancardage, hôpital) ;
bûcherons (chantier sur piste, fuite devant le feu) ; braconniers (coupe illégale repérée par les drones,
filature, poursuite et interpellation par les gardes et la police, risque de départ de feu) ; circulation.
Section `civils` de `data/sim/config.json`, 8 nouvelles règles.

Phase 6 : **vers le prototype** (`docs/PROTOTYPE.md`) : la flotte simulée peut être exportée en **MAVLink**
(visible dans QGroundControl / Mission Planner comme de vrais drones ArduPilot), un drone de la simulation peut être
piloté par un **vrai autopilote ou ArduPilot SITL**, et le **code embarqué du Raspberry Pi** (`onboard/` : caméra
thermique MLX90640, détection, géolocalisation, alerte MAVLink) tourne sur le capteur réel ou sur les images de la
simulation. La détection (`onboard/detection.py`) est le même code dans la simulation et sur le drone.

**Bilan des simulations** (`/bilan`) : chaque simulation calcule ses indicateurs sur la vérité terrain
(`sim/report.py` : délais départ de feu → alerte → confirmation, surface brûlée, boules et lances efficaces, heures
de vol, retours automatiques, pertes de liaison, secours, braconnage, coût de la flotte) ; `tools/campagne.py`
compare des variantes de configuration sur plusieurs graines, en parallèle :

```bash
python tools/campagne.py data/campagnes/implantation_et_moyens.json     # puis http://127.0.0.1:8765/bilan
```

Comparaison à nombres aléatoires communs : le feu a son propre flux aléatoire (graine, 1), de sorte qu'à graine égale
le départ de feu et sa propagation sont les mêmes dans toutes les variantes tant que personne n'intervient dessus ;
un écart entre variantes vient alors des moyens, pas d'un autre tirage du feu.

Doctrine Largueurs : rayon d'action d'environ 1 km l'été à Ifrane (6,2 kg, air à 0,94 kg/m³, voir
[docs/DRONES.md](docs/DRONES.md)) et boules efficaces seulement sur un foyer de quelques minutes. D'où :

- **Carte du risque de départ de feu** (`sim/world/risk.py`) : hypothèse « feux d'origine humaine » = densité de
  routes, pistes et sentiers, sites de visiteurs et lisière des villes, multipliée par la sensibilité de la forêt
  (végétation enclavée dans les villes exclue). Les départs de feu « random » de la simulation sont tirés selon
  cette carte (`fire.allumage_selon_risque`, `false` = uniforme). À remplacer par l'historique des feux s'il est
  disponible.
- **Postes de Largueurs** (`tools/implantation.py ifrane --write`) : abris automatiques au bord des voies (abri,
  chargeur, panneau solaire, passerelle LoRa / 4G, environ 450 €), placés pour couvrir le plus de risque possible
  dans un rayon de 1,2 km ; 6 postes couvrent environ 35 % du risque de la zone surveillée, 12 postes environ 51 %.
  `flotte.postes_largueurs` = nombre de postes utilisés (les mieux classés) ; un Largueur par poste, recharge
  en 1 h, boules rechargées à la main par les gardes. Les autres Largueurs restent à la base (base avancée).
- **Circuits de patrouille des Sentinelles** (remplacés par le quadrillage, voir plus bas ; `flotte.patrouille` =
  `risque` pour les retrouver, `secteurs` = ancien éventail autour de la base) : points de passage choisis pour couvrir le plus de risque à moins de 2,5 km,
  répartis entre les Sentinelles par secteurs de risque égal, boucles ordonnées au plus court et limitées à 40 km
  (autonomie d'été), dans un rayon de 11 km autour de la base. Flotte par défaut : **3 Sentinelles** sur ces
  circuits. Campagnes « Patrouilles » (12 graines, 6 postes) : alerte médiane 9,3 min avec l'ancien plan à
  2 Sentinelles, 4,1 min avec 3 Sentinelles en secteurs, 1,5 min avec 3 Sentinelles sur les circuits du risque
  (1,6 min si les départs de feu sont uniformes) ; 3 feux éteints sur 12 au lieu de 1.
- **Décollage réflexe** : une alerte non confirmée fait décoller aussitôt les deux Largueurs les plus proches capables
  d'y aller ; ils cherchent le foyer en orbites croissantes (caméra thermique verticale) et attaquent dès que le feu est
  confirmé.
- **Convergence des Largueurs** (section « orchestration » de `data/sim/config.json`) : les plus proches capables d'y
  aller et d'en revenir, deux pour 1 ou 2 cellules en feu, quatre au-delà (`largueurs_par_feu`), six pour un feu établi
  (`largueurs_feu_etabli`). Feu mineur : extinction. Feu établi (`freinage`) : ils continuent, en visant la tête du feu
  (cellules jeunes les plus avancées sous le vent) pour la ralentir ; `"freinage": false` les rappelle, comme avant. Ceux
  de la base et de la base avancée rechargent et repartent ; ceux des postes restent au sol une fois vides.
- **Visée des Largueurs** (`flotte.visee_largueurs` : `jeune` par défaut, `proche`) : la cellule vue en feu le plus
  récemment (une boule éteint d'autant mieux que le foyer est jeune), à égalité la plus avancée sous le vent (tête
  du feu) ; chaque Largueur d'un même incident vise une cellule différente, et la boule suivante est revisée.
- **Pompiers guidés par les drones** : départ dès la confirmation du feu (règle « Feu confirmé : départ immédiat
  des pompiers »), le feu établi n'appelant plus qu'un renfort ; le PC choisit, sur la carte du feu tenue par les
  drones, le point de route qui minimise route + établissement des lances (300 m de tuyaux) ou route + marche ;
  au-delà des tuyaux, **attaque à pied guidée** (`services.pompiers.attaque_pied` : marche en forêt selon la pente,
  outils et pulvérisateurs dorsaux 4 fois plus lents qu'une lance, repli si le front dépasse 25 cellules à 150 m).
  `services.pompiers.guidage_drones: false` = ancien comportement (route la plus proche, attente sur la piste).
  Une règle peut être désactivée par configuration (`orchestration.regles_desactivees`), pour les campagnes.
- **Départ réflexe de la base avancée** pour un feu signalé hors de portée de tout Largueur, sans attendre la
  confirmation ; la levée de l'alerte la rappelle (seulement celle de cet incident).
- **Caserne** : position réelle inconnue ; placée par `tools/implantation.py` au point d'Ifrane qui minimise le
  temps de route moyen d'un camion vers les zones à risque (10,4 min ; tout le centre d'Ifrane est équivalent, et
  aucun site hors de la ville ne fait mieux). Marquée « à vérifier ».

Repère : celui de Godot (x vers l'Est, z vers le Sud, en mètres), centré sur la ville d'Ifrane ; la
carte publie la conversion vers latitude / longitude (`meta.geo`), le dashboard s'en sert pour
afficher la carte réelle (fonds relief hors ligne, topographique, satellite, OSM).

Le paquet construit est versionné dans `data/world/ifrane/` : la simulation n'a pas besoin d'Internet.
Les lieux absents d'OpenStreetMap (caserne, base drones, maison forestière, scierie) sont placés
provisoirement : sur la page `/monde`, les faire glisser au bon endroit, copier les coordonnées dans
`data/world/ifrane/zone.json`, puis relancer `build_worldpack.py` (OSM reste en cache, `--refresh` pour le renouveler).

Principe : les drones **n'exécutent que des commandes** et **publient des événements**.
L'orchestrateur écoute les événements et décide via les règles. Changer le comportement
de la flotte = changer les règles, sans toucher au code.

### Communication entre drones (entraide)

`sim/v2v.py`, réglages : section « entraide » de `data/sim/config.json` (`"actif": false` = le PC décide seul).

- **Positions** : chaque drone en vol diffuse une balise LoRa toutes les 10 s (position, rôle, disponibilité, batterie,
  boules) et tient la table des voisins qu'il entend ; les passerelles au sol diffusent l'état des drones posés.
- **Demande d'aide** au drone capable et libre qui arriverait le plus tôt ; refus ou silence : demande au suivant ; liste
  épuisée : les règles du PC reprennent la main. Pour confirmer un feu, le drone qui l'a vu y va lui-même s'il est le plus
  rapide. Quatre demandes : `confirmer`, `attaquer`, `relayer` (liaison masquée), `remplacer` (batterie).
- **Libre** = posé et prêt, en patrouille ou en retour, avec assez de batterie ; jamais en pilotage manuel. Une Sentinelle
  déroutée laisse sa zone sans surveillance.
- **PC** : informé dès qu'un message peut l'atteindre, bouton « Veto » dans le panneau Flotte (les drones ne redemandent
  pas la même aide pour ce feu). Il garde les moyens au sol, la base avancée et le décollage réflexe des Largueurs.
- Un drone masqué par le relief transmet ses alertes de voisin en voisin, et peut obtenir de l'aide sans le PC.
- Non modélisé : collisions de paquets (créneaux calés sur l'heure GPS) ; la limite légale de temps d'émission au Maroc
  (ANRT) reste à vérifier. Pas d'anticollision entre drones.

### Quadrillage des patrouilles

`sim/patrol.py`, réglages : section « quadrillage » de `data/sim/config.json`.

- **Zone automatique** : rectangle de mailles (500 m pour une Sentinelle, 120 m pour un multirotor, 60 m pour un
  Largueur) parcouru en lignes aller-retour. La zone choisie est celle qui apporte le plus par seconde de vol : risque de
  départ de feu × temps écoulé depuis le dernier passage. Une maille survolée est vérifiée (verte sur les cartes).
- **Zone dynamique** : zone entièrement vérifiée, nouvelle zone ; batterie trop basse, retour. Un drone dérouté ou en
  charge reprend ensuite les mailles restantes.
- **Pas d'empiètement** : une nouvelle zone est décalée ou réduite si elle touche celle d'un autre drone ; une zone
  dessinée par l'opérateur est prioritaire, la patrouille automatique dessous lui laisse les mailles communes.
- **Zone dessinée** (carte 2D : « Dessiner une zone » ou « Rectangle » dans le panneau Flotte, « Quadriller une zone » dans
  la fiche d'un drone) : aperçu des mailles et de la trajectoire, choix du drone (ou automatique), de la maille et de la
  mission. `patrouille` : en boucle jusqu'à ce que l'opérateur rende la main ; `intervention` : un passage, tout feu trouvé
  est attaqué (Largueur) ou observé (autres). Refus motivé si la zone est hors de portée ou trop découpée (400 mailles).
- **Cartes** (calque « Quadrillage ») : mailles, avancement, trajectoire restante en pointillé blanc ; en 3D, la trajectoire
  est dessinée à la hauteur de vol.
- Une maille de 500 m est « survolée », pas vue en entier par la caméra thermique (bande d'environ 180 m) : entre les
  lignes, la détection repose sur la fumée.
- Campagne « Quadrillage et convergence » (12 graines, un feu, 90 min ; moyennes) : confirmation 5,4 min au lieu de 7,4 ;
  surface brûlée 23,9 ha au lieu de 31,7 (29,1 avec le quadrillage seul, 28,9 avec la convergence seule) ; feux éteints
  42 % au lieu de 33 %. Contrepartie : 10 pertes de liaison par simulation au lieu de 1,4 (les lignes descendent dans les
  vallées) et 20 boules larguées au lieu de 2. Les écarts entre graines restent grands.

### Vues embarquées (FPV, TPV)

- Drones : la vue FPV suit la visée réelle de la caméra simulée (point observé, inclinaison) ; la vue TPV se place à
  l'opposé du point observé pour le garder dans l'image. Flammes, fumée et cellules brûlées sont celles du feu réel.
- Moyens au sol (fourgons, gardes, police, ambulances, base avancée, grumier) : vue du conducteur et poursuite, dans la
  fiche 2D et en 3D ; quand l'équipe est à pied, les vues la suivent. Modèles : `python tools/make_ground_models.py`.
- **Boîtes de détection** : sur l'image thermique et reportées sur la vue FPV (la boîte reste ancrée au sol quand le drone
  bouge). Voir « Détection sur les images thermiques ».
- Le maillage de Google fond la cime des arbres et les pistes : en forêt dense, un véhicule peut apparaître sur la canopée.

### Détection sur les images thermiques

- **Seuil** (bouton « Seuil » de la fiche) : le détecteur embarqué (`onboard/detection.py`), celui qui déclenche les
  alertes. Une boîte par groupe de pixels au-dessus de 90 °C, avec température et confiance. **Vérité terrain** : pixels qui
  touchent vraiment une cellule en feu. Une image avec feu est archivée au plus toutes les 120 s par drone (section
  « vision » de `data/sim/config.json`).
- **YOLO** : `python -m server.analyzer` (processus séparé, GPU), bouton « YOLO » ; précision et rappel en direct face à la
  vérité terrain.
- **Réentraîner** : `python tools/make_thermal_dataset.py` (scènes tirées au hasard : lieu, heure, météo, âge du feu, scènes
  sans feu, sources trompeuses), `python tools/make_thermal_dataset.py --vol` (images prises en vol, test), puis
  `python -m server.train_yolo --data server/data/dataset/thermique --test server/data/dataset/thermique_vol --imgsz 320 --hsv 0`.
  Modèle : `server/data/models/vision_thermique.pt` (hors dépôt), utilisé d'office par l'analyseur.

### Sources chaudes trompeuses

`sim/world/hotspots.py`, section « sources_chaudes » de `data/sim/config.json` : feux de camp et barbecues sur les sites de
loisirs selon l'heure, bivouacs en forêt (0,5 par heure), braises des cellules brûlées, qui refroidissent (plus vite une fois
arrosées). Elles chauffent l'image thermique selon la part du pixel qu'elles couvrent, sans allumer la forêt. Un point chaud
déjà vérifié depuis moins de 30 min, sans cellule en feu connue, ne relance pas d'alerte. `"actif": false` : images d'avant.

### Avis de YOLO et décision du poste de commandement

`sim/judge.py`, section « vision.yolo » de `data/sim/config.json`.

- **Le seuil décide seul** des alertes et des drones (Éclaireurs, Largueurs, entraide), comme avant.
- **YOLO donne un score par feu** : moyenne de sa confiance sur les 8 dernières images où le seuil voit le point chaud.
  Confirmé : au moins 3 images et 60 %. Non confirmé : au moins 6 images et 30 % au plus.
- **Le PC décide des moyens au sol** (pompiers, garde) : message et fenêtre « Déployer les moyens au sol / Ne pas déployer »,
  avec score, image thermique et indices (évolution de la surface chaude, site de loisirs, zone brûlée). Un « non » peut
  devenir « oui ». Rappel toutes les 2 min (3 au plus), jamais de départ sans réponse.
- **YOLO ne confirme pas, ou sans avis après 2 min** : le PC est prévenu aussi, pour qu'un feu raté par YOLO ne reste pas sans
  décision ; l'avis se précise quand un observateur arrive.
- **Analyseur arrêté** : les moyens au sol partent selon les règles, comme avant. Restent toujours automatiques : feu vu par
  une équipe au sol, évacuations, ambulances, braconniers et base avancée.

### Mesures

- Images prises en vol (2 026 images, 8 simulations avec sources trompeuses, IoU ≥ 0,5) : YOLO précision 97 %, rappel 97 % ;
  seuil 38 % et 96 %.
- Feu par feu (`tools/eval_alertes.py`, 12 simulations de 2 h, 2 bivouacs par heure ; `data/bilans_vision/`) : 58 alertes
  confirmées par le seuil, dont 29 fausses (feux de camp 11, barbecues 11, bivouacs 5, braises 2). YOLO confirme 29 vrais feux
  sur 29 (en 28 s au plus pour les 24 vus par drone) et aucune des 29 fausses alertes : 15 non confirmées, 6 sans avis, 8
  closes avant l'avis. Le modèle précédent, entraîné sans sources trompeuses, en confirmait 19.
- Indices : 21 fausses alertes sur 29 sont près d'un site de loisirs, 1 vrai feu sur 29 ; l'évolution de la surface chaude ne
  sépare pas les deux (souvent stable dans les deux cas).
- Limites : images simulées ; un feu naissant y occupe d'emblée une cellule de 30 m, donc plusieurs pixels, alors qu'un feu de
  camp n'en occupe qu'un. Un vrai départ de feu de 1 m² serait bien plus difficile à distinguer.

### Relief

`python tools/render_relief.py ifrane` régénère les rendus du relief sans réseau (demande `contourpy`) : teintes
d'altitude, ombrage, fortes pentes, courbes de niveau (50 m, cotées tous les 100 m), sommets. Calques actifs par défaut
en 2D et en 3D (fonds Satellite, Relief et Photoréaliste). En 3D, exagération verticale ×1,5 d'office (×1 / ×1,5 / ×2) ;
les altitudes affichées restent réelles et les vues embarquées (FPV, TPV) ne sont pas exagérées. Le modèle de terrain est
à 30 m : les falaises étroites restent adoucies.

## Écrire des règles

```json
{
  "name": "Incendie détecté : déployer",
  "on": "fire_detected",
  "enabled": true,
  "conditions": [ { "field": "event.intensity", "op": ">=", "value": 1 } ],
  "actions": [
    { "type": "dispatch", "role": "action", "count": 2, "target": "event.position" },
    { "type": "orbit", "drone": "surveillance", "target": "event.position" }
  ]
}
```

- `"event.xxx"` lit une donnée de l'événement, `"world.xxx"` l'état du monde.
- Opérateurs : `==`, `!=`, `>`, `>=`, `<`, `<=`, `contains`. Toutes les conditions doivent être vraies.
- Sélecteurs de drones : `"all"`, `"surveillance"`, `"action"`, `"role:action"`, `"available:action"`, `"state:OBSERVE"` (par état), `"ACT-1"`, ou `"event.drone_id"`.
- Dans `log`, `{intensity}` insère une donnée de l'événement et `{world.wind_speed}` une donnée du monde.

Dans l'éditeur en jeu : **Appliquer** (immédiat), **Appliquer + sauvegarder** (`user://rules.json`,
rechargé aux lancements suivants), **Règles par défaut** (revient à `data/rules.json`).

### Événements

| Événement | Émis par | Données principales |
|---|---|---|
| `simulation_started` | monde | `seed` |
| `fire_detected` | drone de surveillance | `drone_id`, `position`, `intensity` |
| `fire_report` | surveillance (toutes les 10 s) | `position`, `intensity` |
| `fire_extinguished` | forêt | `burnt_cells`, `extinguished_cells` |
| `fire_ignited` | carte (vérité terrain) | `position` |
| `tank_empty` · `refill_done` | drone d'action | `drone_id`, `role`, `battery`, `water`, `state` |
| `fire_trucks_departed` · `fire_truck_arrived` | camion de pompiers | `unit_id`, `state`, `water`, `crew`, `crew_aboard` |
| `fire_truck_empty` · `fire_out_of_reach` | camion (citerne vide / feu hors de portée des lances) | idem |
| `fire_truck_returned` · `fire_truck_ready` | camion (rentré / citerne remplie) | idem |
| `battery_low` · `arrived_base` · `drone_ready` · `arrived` | drone | idem |
| `takeoff` | drone (fin de la mise en route au sol) | idem |
| `fire_engaged` | drone d'action arrivé sur le feu | idem + `position` |
| `fire_lost` | surveillance en orbite qui ne voit plus de feu depuis 6 s alors qu'un incendie est encore actif | idem |
| `wind_changed` | météo | `speed`, `direction_deg` |
| `rain_started` · `rain_stopped` · `snow_started` · `snow_stopped` | météo | `duration` (0 = illimitée), `intensity` |
| `nightfall` · `daybreak` | horloge (le soleil passe sous / au-dessus de l'horizon) | `hour`, `day` |
| `time_set` | horloge réglée (curseur, touche T, action `set_time`) | `hour` |
| `fire_danger_changed` | risque feu (0 faible … 4 exceptionnel) | `level`, `name`, `fuel_moisture` (%) |
| `ignition_failed` | forêt : départ de feu refusé (trop humide, neige, arrosé) | `position`, `reason`, `moisture` (%) |
| `spot_fire` | forêt : brandons, saute de feu sous le vent | `position`, `distance` (m) |
| `lightning_strike` | orage : impact de foudre | `position` |
| `storm_damage` | tempête : bilan toutes les 10 s | `broken`, `uprooted`, `total_broken`, `total_uprooted`, `wind_gust` |
| `track_blocked` · `track_cleared` | arbre déraciné en travers d'une piste / piste dégagée | `blockage_id`, `position`, `blocked_tracks` |
| `lumberjacks_clearing` · `lumberjacks_cleared` | grumier en mission de dégagement | `unit_id`, `state`, `mission`, `blockage_id` |
| `flight_restricted` · `flight_allowed` | conditions de vol d'un type de drone (rafales, orage, givrage) | `role`, `reason`, `wind_gust` |
| `drone_weather_return` | drone qui rentre automatiquement (limite de vol dépassée) | idem drone + `reason` |
| `refill_impossible` | drone d'action sans point d'eau utilisable (gel, bassin vide) | idem drone |
| `water_frozen` · `water_thawed` | plan d'eau pris par la glace / libéré | `water`, `index`, `ice_cm`, `usable_points` |
| `basin_low` · `basin_refilled` · `basin_empty` | niveau du bassin DFCI | `level_pct`, `usable_points` |
| `road_state_changed` · `road_icy` | chaussée sèche / mouillée / enneigée / verglacée | `state`, `grip`, `temperature` |
| `tracks_muddy` | pistes praticables / boueuses / très boueuses | `state`, `mud` |
| `lumber_suspended` · `lumber_resumed` | coupes suspendues (pistes très boueuses) / reprises | `reason` |
| `lumber_work_paused` · `lumber_work_resumed` | bûcherons à l'arrêt (rafales > 14 m/s, orage) / reprise | `reason` |
| `park_evacuation` | incendie à moins de 350 m d'un parc de loisirs | `park`, `visitors`, `distance`, `position` |
| `park_evacuated` · `park_reopened` | parc vidé de ses visiteurs / rouvert une fois le feu éteint | `park`, `evacuated` |
| `scenario_step` | scénario | `t`, `type` |
| tout autre nom | action `emit` | libre |

### État du monde (`world.xxx`)

`time`, `fire_active`, `fire_position`, `burning_cells`, `burnt_cells`, `wind_speed`,
`wind_dir_deg`, `raining`, `snowing`, `available_action_drones`, `observing_drones`, `available_fire_trucks`, `engaged_fire_trucks`,
`blocked_tracks`, `trees_broken`, `trees_uprooted`, et l'environnement : `hour`, `day`, `clock` (« 14:05 »), `is_night`,
`sun_elevation`, `temperature` (°C), `humidity` (%), `wind_gust`, `precipitation` (`aucune`, `bruine`, `pluie`, `averse`, `orage`),
`rain_mm_h`, `snow_depth_cm`, `ground_wetness`, `fuel_moisture` (% d'eau des combustibles), `fire_danger` (0 à 4), `fire_danger_name`,
`road_state`, `road_grip`, `track_state`, `track_mud`, `visibility`, `flight_allowed_surveillance`, `flight_allowed_action`,
`flight_reason_surveillance`, `flight_reason_action`, `lake_ice_cm`, `basin_ice_cm`, `basin_level_pct`, `usable_water_points`,
`park_visitors`, `parks_evacuating`, `visitors_evacuated`, `lumber_stopped`.

### Actions

| Type | Paramètres |
|---|---|
| `dispatch` | `role`, `count`, `target`, `min_battery` — envoie les N drones disponibles les plus proches |
| `fight` | `drone`, `target` |
| `refill` · `return_base` · `patrol` · `hold` | `drone` |
| `orbit` | `drone`, `target` |
| `observe` | `drone`, `target` — vol stationnaire d'observation à la verticale du feu |
| `goto` | `drone`, `target` ([x, z] ou [x, y, z]), `altitude` |
| `set_drone_param` | `drone`, `param` (ex. `drop_radius`, `max_speed`), `value` |
| `set_fire_param` | `param` (`spread`, `burn_time`, `wet_duration`), `value` |
| `log` | `message`, `level` (`info`, `warn`, `rule`) |
| `ignite` | `position` (`"random"` ou coordonnées) |
| `set_wind` | `speed`, `direction_deg` (0 = vers l'Est, 90 = Sud, 180 = Ouest/ville) |
| `rain` · `stop_rain` · `snow` · `stop_snow` | `duration`, `intensity` (`bruine`, `pluie`, `averse`, `orage`) |
| `set_time` | `hour` (heure solaire, 0 à 24) |
| `set_time_scale` | `minutes_per_hour` : durée réelle d'une heure simulée |
| `set_temperature` | `offset` : écart (°C) par rapport au cycle normal (canicule, vague de froid) |
| `clear_track` | `blockage` (`"event.blockage_id"` ; absent = toutes les pistes barrées) — envoie un grumier dégager l'arbre tombé |
| `evacuate_park` | `park` (`"event.park"`), `count` — gardes forestiers (police à défaut) envoyés évacuer le public d'un parc |
| `dispatch_firefighters` | `count` (camions disponibles), `target`, ou `unit` (`"FPT-1"`, `"event.unit_id"`) |
| `recall_firefighters` · `refill_fire_truck` | `unit` (`"all"` par défaut) — retour caserne (remplissage automatique) |
| `emit` | `event`, `data` — déclenche un événement personnalisé (enchaîner des règles) |

Toute action accepte un paramètre optionnel **`delay`** (secondes de simulation) : elle est exécutée
après ce délai. Exemple : latence de transmission de l'alerte entre SURV-1 et les drones d'action
(`"delay": 4` sur le `dispatch` de la règle « Incendie détecté »).

### Exemples à essayer

Envoyer un seul drone si le feu est petit, sinon les deux :
```json
{ "name": "Petit feu", "on": "fire_detected",
  "conditions": [ { "field": "event.intensity", "op": "<", "value": 4 } ],
  "actions": [ { "type": "dispatch", "role": "action", "count": 1, "target": "event.position" } ] }
```
(et ajouter la condition `>= 4` à la règle existante)

Renfort automatique quand le feu grossit :
```json
{ "name": "Renfort", "on": "fire_report",
  "conditions": [ { "field": "event.intensity", "op": ">", "value": 25 },
                  { "field": "world.available_action_drones", "op": ">", "value": 0 } ],
  "actions": [ { "type": "dispatch", "role": "action", "count": 1, "target": "event.position" } ] }
```

Largage plus large par vent fort :
```json
{ "name": "Vent fort : élargir le largage", "on": "wind_changed",
  "conditions": [ { "field": "event.speed", "op": ">=", "value": 8 } ],
  "actions": [ { "type": "set_drone_param", "drone": "role:action", "param": "drop_radius", "value": 13 } ] }
```

## Scénarios (automatisations de la carte)

Une chronologie d'actions (même vocabulaire que les règles) déclenchées à `t` secondes :
```json
{ "name": "Mon scénario", "events": [
  { "t": 20, "type": "ignite", "position": [150, 40] },
  { "t": 60, "type": "set_wind", "speed": 10, "direction_deg": 180 },
  { "t": 120, "type": "rain", "duration": 30 } ] }
```
Choisir le scénario dans `data/config.json` → `"scenario"`. `scenarios/orage_tempete_nuit.json`
montre l'environnement : averse, orage et foudre, tempête qui couche des arbres sur les pistes, tombée de la nuit.

## États du monde (`data/world_states.json`)

Chaque élément du monde a des états concrets, calculés à partir de l'environnement. Le catalogue
`data/world_states.json` rassemble tous leurs paramètres (une copie dans `user://world_states.json`
est prioritaire). Il est relu à chaque nouvelle simulation : une simulation relancée (touche N)
repart à l'heure de départ, avec un sol sec, sans neige et sans dégâts de tempête.

- **Temps compressé** : 1 h simulée = `horloge.minutes_reelles_par_heure` minute(s) (1 par défaut,
  réglable en jeu). Toutes les durées du catalogue sont en heures simulées.
- **Jour et nuit** : soleil et lune calculés pour la latitude et la date (`horloge`), aube et crépuscule
  orangés, nuit étoilée, adaptation de l'œil. La nuit : fenêtres allumées selon l'heure, lampadaires,
  phares des voitures et des véhicules de service.
- **Air** : température journalière (minimum à l'aube, maximum l'après-midi, amplitude réduite par les
  nuages, rafraîchie par la pluie), humidité relative tirée d'un point de rosée (haute la nuit, basse
  l'après-midi), rafales.
- **Précipitations** : bruine, pluie, averse, orage (foudre). La neige s'accumule (cm), fond selon la
  température et le soleil, et son eau de fonte humidifie les sols.
- **Surfaces** : sol, feuillage et écorce se mouillent puis sèchent à des vitesses différentes (le
  feuillage sèche vite, l'écorce lentement) ; soleil, vent, chaleur et air sec accélèrent le séchage.
- **Arbres** : flexion de tout l'arbre au vent (tronc et couronne solidaires, rafales qui parcourent la
  forêt, frémissement des feuilles), feuilles et écorce mouillées (assombries, brillantes, coulures),
  neige sur les branches. Tempête : branches cassées (couronne éclaircie, arbre penché) puis
  déracinement (l'arbre tombe sous le vent avec sa motte).
- **Combustibles** (par cellule de 5 m) : humidité de l'herbe (1 h), de la litière (10 h) et du sol (60 h),
  qui tendent vers l'humidité d'équilibre (température + humidité de l'air). Au-dessus du seuil
  d'extinction (30 %), **aucun départ de feu possible** : après une pluie, sous la neige et à la fonte.
  En dessous, la propagation est freinée par l'humidité. Ordres de grandeur : pluie de 40 min →
  forêt ininflammable ~2 à 3 h ; averse ou orage → ~1 jour ; bruine → jamais saturante.
- **Feu** : brandons par vent fort (saute de feu sous le vent), foudre sur végétation sèche, forte
  pluie qui noie des foyers, risque feu (faible → exceptionnel) affiché et exposé aux règles.
- **Pistes barrées** : un arbre déraciné en travers d'une piste DFCI bloque le passage. Pompiers,
  gardes et police font un détour (ou attendent) ; la règle par défaut envoie un grumier : l'équipe
  ébranche et tronçonne l'arbre, charge les grumes (vendues à la scierie), et la piste est rouverte.

- **Eau** (lot 2) : vagues poussées par le vent réel (clapot, moutons d'écume au-delà de ~8 m/s),
  impacts de pluie selon l'intensité. Chaque plan d'eau a sa température (le bassin peu profond se
  refroidit vite, le lac lentement) ; sous 0 °C, la glace prend depuis les berges et épaissit, puis
  fond. Au-delà de 3 cm de glace, les drones ne peuvent plus y puiser : ils vont au point d'eau libre
  le plus proche. Le **bassin DFCI** se vide à chaque remplissage de drone et se remplit avec la pluie.
  Les jets des fontaines s'arrêtent au gel.
- **Routes** (lot 2) : adhérence sec 0,8 · mouillé 0,5 · neige 0,25 · **verglas** 0,1 (chaussée mouillée
  qui gèle). Pistes en terre : **boue** après une forte pluie ; « très boueuse » → coupes de bois
  suspendues.
- **Véhicules** (lot 2) : vitesse et freinage selon l'adhérence (même distance d'arrêt), la visibilité
  (averse, neige, brume, pistes de nuit) et la boue ; les 4x4 (pompiers, gardes) passent mieux que la
  police, les braconniers et les grumiers. Phares allumés aussi de jour par mauvais temps.
- **Drones** (lot 2) : le vent réduit la vitesse sol face au vent (augmente vent arrière), fait pencher
  le drone, secoue (turbulence) et vide la batterie plus vite ; le froid réduit la capacité des
  batteries (~ -30 % à -10 °C). L'eau larguée dérive : le drone vise au vent du foyer. Pluie, neige
  et brume réduisent la portée des capteurs (la nuit, la caméra thermique voit toujours le feu, moins
  bien les personnes). **Limites de vol** : rafales > 10 m/s (surveillance) ou > 15 m/s (action),
  orage, givrage → décollage refusé, retour automatique à la base ; reprise quand les rafales restent
  sous 85 % de la limite pendant 0,3 h. Les règles par défaut engagent alors les pompiers et relancent
  les drones à la reprise.

- **Piétons de la ville** (lot 3) : leur nombre suit l'heure (rues animées le jour, ~20 % dehors vers
  3 h) et la météo (~30 % sous une averse) ; ils sortent ou rentrent loin de la caméra. Sous la pluie,
  parapluies ouverts et pas pressé, vêtements assombris ; sur sol glissant, pas prudent.
- **Personnes au travail** (lot 3) : tout le monde marche moins vite dans la boue, la neige, sur le
  verglas. Les bûcherons arrêtent l'abattage au-delà de 14 m/s de rafales ou sous un orage, et
  reprennent après 0,2 h de calme. Le jet des lances des pompiers est déporté par le vent (portée
  réduite face au vent, allongée vent arrière). Les braconniers viennent plus souvent la nuit et par
  ciel couvert (pluie comprise).
- **Visiteurs des parcs de loisirs** (lot 3) : familles et promeneurs, surtout l'après-midi par beau
  temps (personne la nuit ni sous la pluie). Ils s'assoient sur les bancs, aux tables, sur les nappes et
  les transats, s'allongent dans les hamacs ; les enfants se balancent et jouent. Un incendie à moins de
  350 m déclenche `park_evacuation` : une partie part d'elle-même, la règle par défaut envoie les gardes
  forestiers qui font sortir les autres ; un visiteur à moins de 45 m d'un foyer s'enfuit en courant.
- **Détails au vent** (lot 3) : drapeaux de la caserne, du commissariat et de la maison forestière
  (pendants par calme, déployés et claquant par vent fort), manche à air de la base des drones,
  balançoires et hamacs qui oscillent, jets des fontaines emportés.

Si vous aviez sauvegardé vos règles depuis l'éditeur (`user://rules.json`), les nouvelles règles par
défaut (pistes barrées, tempête, risque feu, nuit, limites de vol, gel, évacuation des parcs) n'y sont pas : « Règles par défaut » les recharge.

## Poste de commandement et base des simulations (`server/`)

Le serveur Python enregistre **chaque simulation** dans une base SQLite
(`server/data/simulations.db`) : événements, journal, positions et états de toutes les unités
(drones, camions, véhicules des gardes, de la police et des braconniers) et état du monde,
une fois par seconde simulée. Un monde généré = une simulation (touche N : nouvelle simulation).

Installation (une fois, avec Python 3.12) :

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r server\requirements.txt
```

Utilisation :

```
.venv\Scripts\python -m server              # démarre le serveur (http://127.0.0.1:8765)
                                            # puis lancer la simulation dans Godot
.venv\Scripts\python -m server.inspect      # liste des simulations enregistrées
.venv\Scripts\python -m server.inspect 3    # détail de la simulation n°3 (--logs : journal complet)
```

L'API REST est documentée sur http://127.0.0.1:8765/docs (`/api/runs`, `/api/runs/{id}`,
`.../events`, `.../logs`, `.../telemetry`, `.../commands`). Sans serveur, la simulation fonctionne
normalement (le pont réessaie toutes les 5 s). Réglages dans `data/config.json` →
`external_bridge` : `enabled`, `url` (`ws://127.0.0.1:8765/sim`), `telemetry_hz` (échantillons par
seconde simulée), `people_record_s` (piétons, pour le replay).

## Dashboard web du poste de commandement

Serveur lancé et simulation ouverte dans Godot : **http://127.0.0.1:8765/** (plusieurs navigateurs
possibles, même en cours de simulation).

- **Carte 2D** calculée par Godot à partir des données du monde (relief, forêt, eau, ville, routes,
  pistes, lieux) : drones orientés selon leur cap, trajet vers leur objectif, véhicules, personnes
  à pied, feu (en flammes / brûlé), visiteurs par parc.
- **Vue opérationnelle** (par défaut) : seulement ce que le PC sait — ses propres moyens, le feu tel
  que l'ont vu les drones en vol et les unités au sol, les braconniers une fois repérés.
  **Vérité terrain** : tout ce qui se passe (démonstration).
- **Commandes des drones** (fiche du drone sélectionné) : patrouille, aller ici / orbiter /
  observer / intervenir (clic sur la carte), ravitailler, filer les braconniers, stationnaire,
  retour base. Un drone commandé passe **sous contrôle manuel** : les règles ne le réaffectent plus
  jusqu'à « Rendre la main à l'orchestrateur ». Batterie faible ou vol interdit par la météo le font
  rentrer quand même (et rendent la main).
- **Engagement des services** : pompiers, gardes, police (clic sur la carte), évacuation des parcs,
  rappel des fourgons.
- **Communications** : messages radio structurés PC ↔ drones ↔ services (filtrables par service,
  un clic centre la carte sur le lieu), message libre de l'opérateur à un service (accusé de
  réception), journal complet et événements bruts.
- **Simulation** (outils de démonstration) : feu ou braconniers au clic ou au hasard, pluie, neige,
  vent, heure, pause et vitesse.

- **Urgences** : victimes en tête de colonne (gravité, état, délai depuis la blessure), croix sur
  la carte (cercle pointillé si la position signalée est approximative), fiche de la victime
  (chronologie, qui l'a signalée, ambulance), ambulances dans les moyens au sol, bouton
  « Envoyer une ambulance » et « Blessé au clic » dans le panneau Simulation.

Liens directs : `/?view=truth` (vérité terrain), `/?select=SURV-2` (drone ou victime sélectionné).

## Historique des simulations (bilans, replay, comparaison)

**http://127.0.0.1:8765/history** (lien « Historique » dans le bandeau du dashboard), serveur lancé ;
la simulation n'a pas besoin d'être ouverte.

- **Simulations** : une ligne par simulation (date, durée, scénario, qui a décidé, feux, surface
  brûlée, victimes, braconniers, vol des drones) ; export ZIP, suppression (définitive, refusée
  pour la simulation en cours) ; cases à cocher pour comparer de 2 à 5 simulations.
- **Bilan** : indicateurs clés, courbes dans le temps (feu, moyens disponibles, victimes, vent,
  humidité, visiteurs — survol pour lire, glisser pour zoomer, double-clic pour revenir) et
  tableaux par thème :
  - feux : épisodes, délai de détection (et par quoi : drone, caméra feu / fumée), délai d'arrivée
    des pompiers, durée, surface brûlée ;
  - secours : délais d'alerte, d'arrivée de l'ambulance et d'admission de chaque victime, qui l'a
    signalée ;
  - braconnage : arrivée, repérage, interpellations ; drones : vol, distance, observation, retours
    batterie / météo ; vision : détections par classe et précision (détecteur simulé) ;
    communications : messages par service, ordres par type ; météo.
- **Replay** : la carte rejoue la simulation (lecture ×1 à ×60, frise cliquable avec les départs de
  feu, blessés, braconniers repérés, interpellations ; Espace = lecture/pause, ← → = ±10 s,
  Maj = ±60 s) : unités, feu (vue opérationnelle ou vérité terrain), piétons, victimes, messages,
  journal et événements à l'instant affiché, image de caméra prise à ce moment. Clic sur une unité :
  son état (batterie, eau, altitude, vitesse).
- **Comparaison** : indicateurs côte à côte (★ = meilleure valeur), une courbe superposée au choix,
  export CSV (séparateur « ; », virgule décimale : s'ouvre directement dans Excel).

Liens directs : `/history#/run/3` (bilan), `/history#/replay/3/600` (replay à 600 s),
`/history?view=truth#/replay/3` (vérité terrain), `/history#/compare/3,5,8`.
API : `/api/runs?summary=true`, `/api/runs/{id}/stats`, `.../series`, `.../replay`,
`.../replay/chunk?t0=&t1=`, `.../export.zip`, `DELETE /api/runs/{id}`, `/api/compare?ids=`,
`/api/compare.csv?ids=`.

Les piétons (visiteurs, pompiers, gardes, policiers, bûcherons, ambulanciers et braconniers à pied)
et les victimes sont enregistrés toutes les 2 s simulées (`external_bridge.people_record_s` dans
`data/config.json`, environ 1 Mo par demi-heure). Les simulations enregistrées avant cette version
n'en ont pas : leur replay montre les unités, le feu et les victimes (reconstituées à partir des
événements), sans les piétons.

## Caméras embarquées des drones (vidéo)

Chaque drone porte une caméra (`scripts/drones/drone_cameras.gd`), rendue **à la demande** dans
un SubViewport avec un rendu allégé (sans SDFGI, SSIL, SSR, SSAO, brouillard volumétrique ni MSAA),
relue sur le GPU sans bloquer le jeu, compressée en JPEG dans un fil de travail, envoyée au serveur
en trame binaire. Rien n'est filmé tant qu'aucun dashboard n'est ouvert ; sans affichage
(`--headless`), les caméras sont éteintes.

- Drone regardé dans le dashboard : 640×360, 8 images/s ; vignettes de tous les drones en vol :
  320×180, 1 image/s (« Mur vidéo »). Réglages : `data/config.json` → `cameras`.
- Nacelle : avant, oblique (défaut), verticale. Mode : visible, thermique, ou auto (thermique la nuit).
- **Caméra thermique simulée** : palette « fer chaud », personnes, moteurs, foyers et lampes en
  clair, forêt et eau froides, sol au soleil tiède ; elle voit à travers la fumée.
- Affichage tête haute dans le dashboard (hauteur, vitesse, cap, batterie, heure), tiré de la
  télémétrie : l'image reste brute pour l'analyse (lot E).
- Bouton « Capture » : image enregistrée dans `server/data/captures/` et dans la base (table
  `images`, `/api/runs/{id}/images`). Flux : `/video/{drone}` (MJPEG), dernière image :
  `/api/video/{drone}.jpg`.
- Coût mesuré (RTX 4060 portable, fenêtre 1600×900) : ~33 images/s sans caméra, moins de 1 % de
  perte pour les vignettes, ~8 % pour le drone regardé à 8 images/s.

Couches de rendu (`scripts/render/render_layers.gd`) : les étiquettes et aides d'affichage ne sont
jamais filmées, chaque drone ne voit pas sa propre carcasse, les signatures thermiques ne sont vues
que par les caméras en mode thermique.

## Vision par ordinateur (lot E1 : détecteur simulé)

Pour chaque image d'une caméra embarquée, `scripts/drones/vision_sim.gd` calcule :

- la **vérité terrain** : boîtes exactes des objets réellement visibles (dans le champ, assez
  grands, pas masqués par la canopée) — classes `personne`, `personne_a_terre`, `vehicule`, `feu`,
  `fumee` ;
- les **détections** d'un détecteur réaliste : confiance selon la taille à l'écran, l'occultation,
  la météo, la nuit et le mode (thermique : personnes et feu mieux vus, fumée invisible), boîtes un
  peu décalées, oublis et rares fausses alertes.

Dans le dashboard, les boîtes s'affichent sur la vidéo (détections ou vérité terrain) et la fiche du
drone liste l'analyse de l'image ; le filtre « Vision » des communications regroupe les alertes.

Les détections assez sûres (`vision.alert_threshold`) produisent des événements pour les règles :
`vision_person` (avec la zone, la nuit, le personnel du PC, et `suspect` : personne en forêt
protégée hors parcs et pistes, ou de nuit), `vision_casualty`, `vision_vehicle`, `vision_fire`,
`vision_smoke`. Règles par défaut : fumée vue de loin sans feu connu → le drone va voir ;
personne à terre → signalée aux urgences ; personne suspecte → message aux gardes ; flammes vues →
message au PC. Les images avec détection sont **archivées automatiquement**
(`vision.archive_threshold`, au plus une par drone et par classe toutes les 10 s) ; les détections
sont en base (`/api/runs/{id}/detections`).

**Jeu de données synthétique** (pour entraîner YOLO, lot E2) : panneau Simulation → « Jeu de
données : Enregistrer », ou `POST /api/dataset {"action": "start", "name": "synthetique"}`. Chaque
image reçue est enregistrée dans `server/data/dataset/<nom>/` avec ses annotations exactes au
format YOLO (`images/`, `labels/`, `data.yaml`, contexte de prise de vue dans `meta.jsonl`).

## Vision par ordinateur (lot E2 : YOLO)

Installation (une fois, ~3 Go) :

```
.venv\Scripts\python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\python -m pip install ultralytics
```

1. **Générer le jeu de données** (serveur + Godot EN FENÊTRE lancés) :
   `.venv\Scripts\python -m server.dataset_director --minutes 30 --name synthetique` — le
   directeur envoie des drones filmer des sujets variés (parcs, véhicules, feux, blessés, ville,
   forêt), à diverses altitudes, angles et modes, provoque feux, braconniers, blessés et pluie ;
   le temps compressé fait alterner le jour et la nuit.
2. **Entraîner et évaluer** : `.venv\Scripts\python -m server.train_yolo --data server/data/dataset/synthetique`
   — découpage apprentissage / validation par tranches de temps, évaluation de YOLO COCO non
   adapté (référence), fine-tuning, même évaluation (AP50 par classe, visible / thermique).
   Résultat : `server/data/models/vision_synthetique.pt` et `.json` (scores).
3. **Analyser en direct** : `.venv\Scripts\python -m server.analyzer` (processus séparé, GPU).
   Dans le dashboard, boîtes « YOLO » sur la vidéo et précision / rappel en direct face à la
   vérité terrain. Pour que YOLO produise les événements `vision_*` (géolocalisation des boîtes
   par lancer de rayon depuis la caméra), `data/config.json` → `vision.events_source` :
   `simulee` (défaut), `yolo` ou `both`.

Licences : Ultralytics (YOLO) est sous AGPL-3.0. Les poids de modèles tiers (`.pt`) sont des
fichiers « pickle » qui peuvent exécuter du code au chargement : ne charger que des modèles de
sources de confiance.

## Service des urgences (blessés et ambulances)

Trois ambulances (`urgences.ambulances`) attendent dans la cour de l'hôpital, avec 2 ambulanciers
et un brancard chacune.

- **Blessures** — toujours provoquées par une situation de la simulation : fumée et brûlures près
  d'un foyer (visiteurs surtout), coup de chaleur des pompiers qui attaquent longtemps à la lance,
  tronçonneuse (bûcherons, braconniers), arbre déraciné par la tempête qui tombe sur quelqu'un,
  chute pendant une interpellation. Le blessé reste au sol ; son état de santé baisse tant que
  personne ne le soigne et sa gravité s'aggrave (légère → grave → critique). Pas de décès par
  défaut (`urgences.deces: true` pour les activer).
- **Alerte** — par radio par un équipier (position exacte), par un **drone** qui survole une
  personne à terre (position exacte), ou par un témoin qui appelle le 15 (30 à 90 s plus tard,
  position approximative). Un blessé que personne n'a vu n'apparaît qu'en vérité terrain.
- **Secours** (règles par défaut, modifiables) : victime signalée → ambulance la plus proche ;
  route jusqu'au point carrossable le plus proche, puis les ambulanciers finissent à pied ;
  victime en zone de feu → attente de la sécurisation ; victime introuvable au point signalé →
  un drone de surveillance va la localiser ; soins, brancardage, transport, admission à l'hôpital ;
  ambulance libérée → victime en attente la plus grave.
- Un grumier dont un bûcheron est blessé rentre et reste hors service ; un fourgon ou une
  patrouille repart sans son équipier blessé.
- La base garde la fiche de chaque victime et les **délais** de la chaîne de secours (alerte,
  arrivée, admission) : `python -m server.inspect <n°>` ou `/api/runs/{id}/casualties`.
Le serveur n'accepte qu'une liste fermée d'ordres, aux paramètres bornés (`server/commands.py`).
Le flux temps réel est envoyé 5 fois par seconde réelle (`external_bridge.live_hz`) ; la base
enregistre 1 échantillon par seconde simulée (`telemetry_hz`), les messages radio, les ordres de
l'opérateur et l'historique de la couche feu.

## Orchestrateur externe (n8n ou Python)

Par défaut le serveur est **observateur** : il enregistre sans rien décider, ce sont les règles
locales qui pilotent. En mode **décideur**, il renvoie aussi des ordres :

1. Logique Python d'exemple (`server/policy.py`) : `.venv\Scripts\python -m server --mode decideur`
   Avec n8n : `set N8N_WEBHOOK_URL=http://localhost:5678/webhook/drones` puis la même commande.
2. En jeu (Tab), décocher **Règles locales actives** pour que seul l'orchestrateur externe décide.
   Les ordres envoyés sont enregistrés dans la base (table `commands`).

Workflow n8n minimal : **Webhook** (POST, reçoit `{name, data, world}`) → **Code / Switch**
(décide selon `name`) → **Respond to Webhook** renvoyant `{"actions": [ ... ]}`.
Latence acceptable pour des décisions de mission ; le vol reste géré dans Godot.

## Réglages (`data/config.json`)

- `seed` : graine de la carte (même graine = même monde, utile pour comparer des stratégies).
- `drone` : `startup_time` (mise en route des moteurs au sol avant décollage, en s), `visual_scale` (taille d'affichage des drones), `surveillance_scale` (taille du drone de surveillance relative aux drones d'action, 0.6 par défaut), `distance_boost_max` (grossissement max des drones vus de loin, 1.5), vitesse, altitudes, batterie, capacité d'eau, rayon de largage, rayon de détection…
- `fire` : `spread` (vitesse de propagation), `burn_time`, `wet_duration`.
- `wind` : vent initial.

## Export

Pour exporter le jeu, ajouter `*.json` dans *Projet → Exporter → Ressources → Filtres pour exporter
les fichiers non-ressources*, sinon les règles et scénarios ne seront pas inclus.

## Collisions

Les drones ont un encombrement physique (rayon et hauteur calculés depuis leur modèle 3D).
- **Décor** : une grille d'obstacles (relief, lac, immeubles, arbres, bâtiment de la base) donne la
  hauteur sûre en tout point. Les drones anticipent l'obstacle devant eux et montent pour le franchir ;
  une contrainte stricte les empêche d'y pénétrer (ils s'arrêtent et montent face à une façade).
- **Entre drones** : évitement anticipé + contrainte stricte : les volumes ne se chevauchent jamais
  (un drone posé reste fixe, celui qui vole s'écarte).

## Ville vivante

- **Voitures** (`city.cars`, 45 par défaut) : circulent à droite dans les rues, gardent leurs
  distances (freinage proportionnel à la vitesse), un seul véhicule à la fois dans un carrefour, et
  **se rangent sur le côté et s'arrêtent** à l'approche d'un camion de pompiers.
- **Piétons** (`city.pedestrians_per_block`, ~12 par îlot + promeneurs dans les allées des parcs) : font le tour des îlots sur les trottoirs
  dans les deux sens, ralentissent derrière un piéton plus lent, marquent des pauses.

## Caserne de pompiers

À l'est de la ville, sur la rue qui mène à la forêt : remise, tour de séchage, cour, **2 fourgons
pompe-tonne (FPT-1, FPT-2)** et **8 pompiers** (par camion : conducteur, chef d'agrès au casque rouge,
2 équipiers). Réglages : `fire_service.trucks`, `crew_per_truck`, `water_capacity`.

Déroulé d'une intervention :
1. Alerte (règle « Incendie détecté ») → l'équipage court vers son camion et monte à bord.
2. Trajet gyrophares allumés : rues → route d'accès → **pistes forestières DFCI** (bandes sans
   arbres qui quadrillent la forêt, tracé non affiché par défaut : `roads.show_forest_tracks`)
   jusqu'au point le plus proche du foyer réel. Deux camions ne se
   placent pas au même endroit.
3. Établissement : les équipiers déroulent les tuyaux (45 m max), se placent à distance de sécurité et
   **éteignent réellement les cellules visées** à la lance ; ils reculent si le feu s'approche ; le
   conducteur reste à la pompe.
4. Citerne vide → retour caserne, remplissage, et réengagement si le feu est toujours actif.
   Feu hors de portée → repli des lances et repositionnement. Feu maîtrisé → retour caserne.

Toutes ces décisions passent par les règles (`data/rules.json`), comme pour les drones. Les camions
se suivent aussi à la caméra (panneau CAMÉRA : FPT-1 / FPT-2, vue embarquée dans la cabine en FPV).

## Surveillance à deux drones

La forêt (~510 × 660 m, sur une carte de 1,2 km) est partagée en trois bandes, une par drone de surveillance.
Quand l'un détecte un feu, **il quitte sa ronde et se met en vol stationnaire à la verticale du
foyer** (55 m au-dessus du sol) et l'observe **jusqu'à ce que l'incendie soit éteint**, puis reprend
sa ronde ; l'autre continue sa ronde pendant ce temps. S'il doit rentrer recharger sa batterie, il
revient se placer au-dessus du feu une fois rechargé si personne d'autre ne l'observe. Un foyer apparu à plus de
100 m de l'incendie connu, et que personne ne surveille, est signalé comme une nouvelle détection.

## Rendu réaliste

- **Ciel et lumière** : ciel photographique HDRI qui éclaire la scène ; soleil placé à la position
  exacte du soleil de la photo (48°) ; illumination globale SDFGI, occlusion ambiante (SSAO/SSIL),
  réflexions (SSR), perspective aérienne, brouillard volumétrique, tonemapping AgX.
- **Sol** : textures photo mélangées selon la zone et la pente (prairie, sol forestier qui suit la
  densité des arbres, roche, berges sableuses, béton urbain) ; **le sol se calcine en direct** là où le
  feu passe ; paysage lointain (collines, montagnes, forêts en 3D jusqu'à 700 m).
- **Végétation** : pins à étages de branches, feuillus dans les parcs, balancement au vent,
  translucidité ; les arbres en feu se carbonisent puis ne laissent qu'un squelette noirci.
- **Ville** : 4 styles de façades photo, fenêtres vitrées réfléchissantes, vitrines, toits en gravier
  avec équipements ; chaussée avec marquage (axe, rives, passages piétons, lignes d'arrêt) ;
  voitures modélisées (berlines), piétons à taille réelle.
- **Feu** : flammes animées (sol + couronne des arbres), fumée éclairée par le soleil, colonne de fumée
  volumétrique qui projette son ombre, braises.
- **Météo** : sous la pluie les surfaces se mouillent progressivement (flaques, reflets) puis sèchent ;
  la neige s'accumule sur le sol, les toits et les arbres, puis fond.
- **Échelle des drones** : ~8,5 m d'envergure (action) et ~4,7 m (surveillance), agrandis pour rester visibles — `drone.visual_scale`,
  `surveillance_scale` ; repères au sol affichés seulement quand la caméra est loin.

Performances mesurées : ~55 images/s en vue d'ensemble (1600×900, RTX 4060 portable).
Pour une machine plus modeste : désactiver `sdfgi_enabled` / `volumetric_fog_enabled` dans
`scripts/render/atmosphere.gd`.

## Points d'eau

Les drones d'action se remplissent au **point d'eau le plus proche** : le lac (nord-ouest de la
forêt) ou le **bassin DFCI** (réserve d'eau en béton de 30 × 30 m, dans une clairière au cœur du
massif, en (390, 15)), chacun à sa place pour ne pas gêner les autres.
