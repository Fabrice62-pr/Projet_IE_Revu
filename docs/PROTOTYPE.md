# Vers le prototype : MAVLink, ArduPilot SITL, matériel dans la boucle

La simulation et le drone réel parlent le même langage, **MAVLink**, celui des autopilotes ArduPilot et PX4.
Trois briques permettent de passer progressivement de la simulation au vol réel :

| Brique | Fichier | Rôle |
|---|---|---|
| Exportateur | `sim/mavlink_link.py` (`MavlinkExporter`) | la flotte **simulée** apparaît dans QGroundControl / Mission Planner comme de vrais drones ArduPilot |
| Véhicule externe | `sim/mavlink_link.py` (`MavlinkVehicle`) | un drone de la simulation est piloté par un **vrai autopilote** (Pixhawk) ou par **ArduPilot SITL** |
| Code embarqué | `onboard/` | programme du **Raspberry Pi** : caméra thermique → détection → géolocalisation → alerte MAVLink |

La détection des points chauds (`onboard/detection.py`) est **le même code** dans la simulation et sur le drone :
ce qui est validé en simulation est ce qui vole.

## Étapes

1. **Simulation seule** : `python -m sim` (rien à configurer).
2. **Flotte simulée dans QGroundControl** : activer l'exportateur.
3. **Code embarqué sur images simulées** : le programme du Raspberry Pi tourne sur le PC, avec les images
   et la télémétrie de la simulation.
4. **ArduPilot SITL** : un vrai firmware ArduCopter simulé pilote ECL-1 au-dessus d'Ifrane.
5. **Matériel dans la boucle** : Raspberry Pi réel (capteur MLX90640 réel) relié à SITL ou au Pixhawk au sol.
6. **Vol réel** (après autorisations) : Pixhawk + Raspberry Pi à bord, radio de télémétrie vers le PC.

## 2. Flotte simulée dans QGroundControl

`data/sim/config.json` :

```json
"mavlink": { "exportateur": { "actif": true, "url": "udpout:127.0.0.1:14550", "hz": 4 } }
```

Lancer `python -m sim` puis QGroundControl : les 11 drones apparaissent (identifiants système 1 à 11 dans
l'ordre de la flotte : SEN-1 = 1, SEN-2 = 2, ECL-1 = 3 … LAR-3 = 11), avec position, altitude, cap, vitesse,
batterie, mode (AUTO = patrouille, GUIDED = mission, LOITER, RTL, LAND) et les messages des drones (STATUSTEXT).
Depuis QGroundControl : « Go to location », RTL, Land, Loiter, changement de mode. Le drone passe alors sous
contrôle manuel, comme un ordre du poste de commandement (le bouton « Rendre la main » du dashboard le rend aux règles).

Testé avec un poste sol pymavlink (annonce des 11 véhicules, paramètres, liste de missions, DO_REPOSITION, RTL).
QGroundControl lui-même n'a pas été testé dans cet environnement.

## 3. Code embarqué sur images simulées

```json
"mavlink":   { "exportateur": { "actif": true, "url": "udpout:127.0.0.1:14550", "copies": ["127.0.0.1:14580"] } },
"compagnon": [ { "actif": true, "drone": "ECL-1", "udp": "127.0.0.1:5600", "remplace_detection": true } ]
```

```bash
python -m sim
python -m onboard --source udp:0.0.0.0:5600 --mavlink udpin:0.0.0.0:14580 --sysid 3
```

La simulation envoie les images thermiques brutes d'ECL-1 (32 × 24, °C) au programme embarqué, qui reçoit aussi
la télémétrie d'ECL-1 (position, cap, hauteur au-dessus du terrain). Il détecte, géolocalise et renvoie
« FEU lat lon T°C » en STATUSTEXT ; la simulation l'affiche « [IA embarquée] » et le traite comme une
détection d'ECL-1 (confirmation du feu, règles…). Avec `remplace_detection`, la simulation ne détecte plus
elle-même pour ce drone : c'est le code embarqué qui décide. Testé : feu confirmé à 9 m près par l'alerte embarquée.

## 4. ArduPilot SITL (sous WSL2 / Ubuntu)

```bash
git clone --recurse-submodules https://github.com/ArduPilot/ardupilot && cd ardupilot
Tools/environment_install/install-prereqs-ubuntu.sh -y && . ~/.profile
echo "Ifrane=33.492060,-5.081890,1728,0" >> Tools/autotest/locations.txt    # base drones (zone.json)
# adresse du PC Windows vue depuis WSL : ip route | grep default
sim_vehicle.py -v ArduCopter -f quad -L Ifrane --out=udp:<IP_WINDOWS>:14560 --out=udp:<IP_WINDOWS>:14550
```

`data/sim/config.json` :

```json
"mavlink": { "vehicules": [ { "actif": true, "drone": "ECL-1", "url": "udpin:0.0.0.0:14560", "sysid": 1 } ] }
```

ECL-1 n'est plus simulé par le moteur : sa position, sa batterie et son mode viennent d'ArduCopter, et les missions
décidées par les règles lui sont envoyées en MAVLink (GUIDED, armement, décollage, consignes de position,
orbite par points successifs, RTL). La simulation lui fournit toujours sa caméra thermique simulée et sa liaison
radio. La logique a été testée en boucle avec l'exportateur jouant le rôle de l'autopilote ; **pas encore avec SITL**.

## 5–6. Matériel

### Câblage du Raspberry Pi 5

| Élément | Liaison | Broches |
|---|---|---|
| Pixhawk 2.4.8, port TELEM2 | UART, 921 600 bauds | TX GPIO14 (8) → RX, RX GPIO15 (10) ← TX, GND (6) |
| MLX90640 (0x33) | I2C1 | SDA GPIO2 (3), SCL GPIO3 (5), 3,3 V (1), GND |
| TF-Luna | I2C ou UART du Pixhawk (télémètre ArduPilot) | — |
| Hailo-8L (AI Kit) | PCIe (M.2 HAT+) | — |

`/boot/firmware/config.txt` : `dtparam=i2c_arm=on`, `dtparam=i2c_arm_baudrate=1000000`, `enable_uart=1`,
`dtoverlay=disable-bt` (UART principal sur GPIO14/15, `/dev/serial0`).

```bash
python -m venv ~/drone && . ~/drone/bin/activate
pip install -r onboard/requirements.txt
python -m onboard --source mlx90640 --mavlink /dev/serial0 --baud 921600 --pitch -45
```

### Paramètres ArduCopter (à vérifier avec la documentation de la version installée)

| Paramètre | Valeur | Rôle |
|---|---|---|
| `SERIAL2_PROTOCOL` | 2 | MAVLink 2 sur TELEM2 (Raspberry Pi) |
| `SERIAL2_BAUD` | 921 | 921 600 bauds |
| `SYSID_THISMAV` | 3 (ECL-1) | identifiant du drone dans la flotte |
| `FS_GCS_ENABLE` | 1 | retour automatique sur perte de liaison (comme la simulation, 120 s) |
| `BATT_FS_LOW_ACT` | 2 | RTL sur batterie faible |
| `TERRAIN_ENABLE` | 1 | hauteur au-dessus du terrain (TERRAIN_REPORT, utilisée par `onboard`) |
| `FENCE_ENABLE` | 1 | barrière géographique de la zone autorisée |

### Avant tout vol

- **Autorisations** : importation et vol de drones soumis à autorisation au Maroc ; puissance radio 868 MHz à vérifier
  auprès de l'ANRT.
- Essais au sol : moteurs sans hélices, failsafes (coupure radio, batterie), barrière géographique.
- Premier vol en mode manuel assisté (LOITER) avec un télépilote, loin de la forêt.

## Géolocalisation sur le relief

Le programme embarqué charge le modèle de terrain de la zone (`--terrain data/world/ifrane` : `grids.npz` 2 Mo et
`meta.json` à copier sur le Pi) et lance le rayon du pixel jusqu'au relief, à partir de l'altitude absolue de
l'autopilote. Évaluation sur 60 situations simulées en terrain pentu (> 12°), drone à 150–450 m :

| Méthode | Erreur médiane | 90e centile | Maximum |
|---|---|---|---|
| Sol plat | 67 m | 364 m | 745 m |
| Relief embarqué | 4,6 m | 18 m | 87 m |

Résultat optimiste : la simulation utilise le même modèle de terrain. En réel s'ajoutent l'erreur du MNT
Copernicus (quelques mètres) et celle de l'altitude GPS / baromètre.

## Vision visible (YOLO feu / fumée)

`onboard/vision.py` : détection sur la Camera Module 3 (`--visible picam`) ou un dossier d'images
(`--visible dossier:CHEMIN`) ; base de la fumée et centre du feu géolocalisés sur le relief ; alertes
`FUMEE` / `FEUV` (la simulation les traite comme une détection de fumée du drone).

Modèle par défaut : `server/data/models/ref/feu_fumee_uav_yolo26m.pt` (classes fire, smoke). Évalué sur
485 images **réelles** (`python tools/eval_vision_reelle.py` : échantillon FireViewer, FASDD et Pyro-SDIS) :

| Classe | Rappel | Précision |
|---|---|---|
| Fumée | 70 % | 73 % |
| Feu | 84 % | 75 % |

Fausse alerte sur 10 % des images sans feu (13 / 124) : la confirmation thermique (Éclaireur) reste nécessaire.
Sur les images rendues par Godot, ce modèle détecte mal (écart de domaine) : l'évaluer sur des images réelles.

Moteurs : processeur (ultralytics ; ~20 ms par image sur le PC de développement ; sur le processeur du Pi 5,
préférer un petit modèle « n » en 320 px) ou **Hailo-8L** (`--model feu_fumee.hef`, via `picamera2.devices.Hailo`).
Compilation pour Hailo (PC Ubuntu x86 avec le Hailo Dataflow Compiler) : export ONNX
(`yolo export model=... format=onnx imgsz=640 opset=11`), puis compilation pour `hailo8l` avec le Hailo Model
Zoo (architecture prise en charge, ex. YOLOv8 s/m, et ~100 images de calibration du domaine). L'architecture
« YOLO26 » du modèle de référence n'est peut-être pas prise en charge : prévoir de ré-entraîner un YOLOv8 sur les
mêmes données (FASDD, D-Fire, FLAME). **Le chemin Hailo n'a pas été testé** (pas de matériel ici).

## Limites actuelles

- Inclinaison de la caméra : fournie par l'en-tête des images simulées ; sur le drone réel, angle de montage fixe
  (`--pitch`) ou nacelle (message MAVLink de la nacelle, non géré).
- Vision visible : chemin Hailo-8L non testé ; modèle à ré-entraîner sur une architecture compatible Hailo.
