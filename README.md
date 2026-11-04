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
  orchestration/external_bridge.gd   pont WebSocket vers n8n / Python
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
tools/bridge_server.py         serveur pont (logique Python ou webhook n8n)
tools/download_assets.py       télécharge les textures / le ciel CC0 (Poly Haven)
tools/compute_sun.gd           calcule la direction du soleil du ciel HDRI -> assets/sky/sun.json
```

Principe : les drones **n'exécutent que des commandes** et **publient des événements**.
L'orchestrateur écoute les événements et décide via les règles. Changer le comportement
de la flotte = changer les règles, sans toucher au code.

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

## Orchestrateur externe (n8n ou Python)

1. `pip install websockets`
2. Logique Python d'exemple : `python tools/bridge_server.py`
   Avec n8n : `N8N_WEBHOOK_URL=http://localhost:5678/webhook/drones python tools/bridge_server.py`
3. Dans `data/config.json` : `"external_bridge": { "enabled": true }`
4. En jeu (Tab), décocher **Règles locales actives** pour que seul l'orchestrateur externe décide.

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
