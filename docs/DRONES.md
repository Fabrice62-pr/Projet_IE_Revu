# Flotte de drones low-cost — fiches et performances calculées

Généré par `python tools/drone_specs.py` à partir de `data/drones/*.json` et du modèle physique
de la simulation (`sim/drones/physics.py`), pour la base d'Ifrane (1730 m d'altitude).
Prix indicatifs (composants grand public), à vérifier avant achat.

## Synthèse

| Modèle | Rôle | Masse au décollage | Énergie | Croisière | Autonomie été, 30 °C | Autonomie hiver, 0 °C | Rayon d'action été, 30 °C | Rayon d'action hiver, 0 °C | Coût |
|---|---|---|---|---|---|---|---|---|---|
| **Éclaireur** | Avion à décollage vertical (quadplane 4+1) de confirmation  | 4.81 kg | 386 Wh | 20 m/s | 97 min | 87 min | 42.4 km | 35.5 km | 1350 € |
| **Largueur** | Avion à décollage vertical (quadplane 4+1) d'attaque des départs de feu  | 16.47 kg | 1157 Wh | 23 m/s | 84 min | 75 min | 39.9 km | 33.4 km | 2975 € |
| **Relais** | Quadricoptère relais radio LoRa  | 1.57 kg | 78 Wh | 11 m/s | 29 min | 25 min | 4.7 km | 3.8 km | 340 € |
| **Sentinelle** | Aile volante de patrouille longue durée  | 3.14 kg | 154 Wh | 18 m/s | 59 min | 52 min | 21.3 km | 17.6 km | 655 € |

Rayon d'action : aller, 5 min sur zone, retour, 10 % de réserve et 15 % de marge, sans vent.
Le vent le réduit fortement au retour face au vent : la simulation le calcule à chaque mission.

## Éclaireur (ECL-n)

Avion à décollage vertical (quadplane 4+1) de confirmation : décolle et atterrit à la verticale, vole en avion jusqu'à l'alerte (toute la carte depuis sa base), confirme le feu en thermique en orbite, le localise précisément et suit son évolution. IA embarquée (YOLO sur Hailo-8L).

| | |
|---|---|
| Type | avion à décollage vertical (quadplane 4+1) |
| Chassis | Quadplane 4+1 EPO 1,9 m (type Mini Talon VTOL) |
| Masse vide kg | 2.6 |
| Rotors | 4 |
| Helice pouces | 13 |
| Propulsion | 4 moteurs de sustentation 3110 900 KV, hélices 13" ; 1 moteur propulsif 3515 650 KV, hélice 11x7 ; ESC 5 x 40 A |
| Envergure m | 1.9 |
| Surface alaire m2 | 0.48 |
| Batterie | Li-ion 4S7P 21700 (Molicel P45B) — 386 Wh utilisables |
| Contrôleur de vol | Matek H743-WING (ArduPlane, QuadPlane : Q_ENABLE = 1) |
| Calcul embarqué | Raspberry Pi 5 4 Go + Hailo-8L (AI Kit, 13 TOPS) |
| Radio | LoRa SX1276 868 MHz + télémétrie SiK |
| Puissance en croisière à Ifrane (25 °C) | 237 W |
| Vent maximal | 12 m/s |

**Capteurs**

- Melexis MLX90640 BAA (thermique, 32×24 px, champ 55°×35°)
- Raspberry Pi Camera Module 3 (visible, 4608×2592 px, champ 66°×41°)
- Benewake TF-Luna (telemetre)
- Bosch BME680 (gaz)
- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Cellule quadplane EPO 1,9 m, poutres carbone | 260 € |
| 4 moteurs 3110 + 1 moteur 3515, 5 ESC 40 A, hélices | 230 € |
| Matek H743-WING + GPS M10 + capteur de vitesse air | 150 € |
| Li-ion 4S7P 21700 (x2 pour l'échange) | 390 € |
| Raspberry Pi 5 4 Go + AI Kit Hailo-8L | 140 € |
| MLX90640 BAA + Camera Module 3 | 95 € |
| TF-Luna + BME680 | 40 € |
| LoRa SX1276 + radio SiK | 45 € |
| **Total** | **1350 €** |

## Largueur (LAR-n)

Avion à décollage vertical (quadplane 4+1) d'attaque des départs de feu : vole en avion jusqu'au feu (toute la carte depuis son poste), passe en vol stationnaire au-dessus du point chaud désigné par la caméra thermique et largue ses boules extinctrices. Efficace uniquement sur un feu naissant.

| | |
|---|---|
| Type | avion à décollage vertical (quadplane 4+1) |
| Chassis | Quadplane 4+1 fibre de carbone 2,6 m (classe 3 kg de charge utile) |
| Masse vide kg | 7.3 |
| Rotors | 4 |
| Helice pouces | 22 |
| Propulsion | 4 moteurs de sustentation 6215 170 KV, hélices 22" ; 1 moteur propulsif 5015 300 KV, hélice 18x10 ; ESC 5 x 80 A (12S) |
| Envergure m | 2.6 |
| Surface alaire m2 | 0.95 |
| Batterie | Li-ion 12S7P 21700 (Molicel P45B) — 1157 Wh utilisables |
| Contrôleur de vol | Matek H743-WING (ArduPlane, QuadPlane : Q_ENABLE = 1) |
| Calcul embarqué | Raspberry Pi 5 4 Go + Hailo-8L (visée des points chauds) |
| Radio | LoRa SX1276 868 MHz + télémétrie SiK |
| Puissance en croisière à Ifrane (25 °C) | 823 W |
| Vent maximal | 12 m/s |
| Charge utile | 2 × Boule extinctrice (poudre ABC, déclenchement au contact des flammes) (1.3 kg) |

**Capteurs**

- Melexis MLX90640 BAA (thermique, 32×24 px, champ 55°×35°)
- Benewake TF-Luna (telemetre)
- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Cellule quadplane carbone 2,6 m, poutres, train | 950 € |
| 4 moteurs 6215 + 1 moteur 5015, 5 ESC 80 A, hélices 22" et 18" | 780 € |
| Matek H743-WING + GPS M10 + capteur de vitesse air | 150 € |
| Li-ion 12S7P 21700 | 720 € |
| Raspberry Pi 5 + AI Kit Hailo-8L | 140 € |
| MLX90640 + TF-Luna | 85 € |
| Pince de largage (2 servos), LoRa, radio SiK | 70 € |
| Boules extinctrices 1,3 kg (x2, consommables) | 80 € |
| **Total** | **2975 €** |

## Relais (REL-n)

Quadricoptère relais radio LoRa : rétablit la liaison avec les drones masqués par le relief. Se pose sur un point haut dégagé quand c'est possible (relais posé : plusieurs heures d'autonomie, moteurs coupés).

| | |
|---|---|
| Type | multirotor |
| Chassis | F450 (450 mm) |
| Masse vide kg | 0.95 |
| Rotors | 4 |
| Helice pouces | 10 |
| Propulsion | 4 moteurs 2216 920 KV, ESC 4 x 30 A |
| Batterie | LiPo 4S 6200 mAh — 78 Wh utilisables |
| Contrôleur de vol | Pixhawk 2.4.8 (ArduCopter) |
| Calcul embarqué | ESP32 (passerelle LoRa) |
| Radio | LoRa SX1276 868 MHz, antenne 5 dBi |
| Puissance en croisière à Ifrane (25 °C) | 161 W |
| Puissance en stationnaire à Ifrane (25 °C) | 190 W |
| Vent maximal | 10 m/s |

**Capteurs**

- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Châssis F450, 4 moteurs 2216, ESC, hélices 10" | 95 € |
| Pixhawk 2.4.8 + GPS M10 | 120 € |
| LiPo 4S 6200 mAh | 70 € |
| ESP32 + LoRa SX1276 + antenne 5 dBi | 35 € |
| Pieds d'atterrissage tout-terrain | 20 € |
| **Total** | **340 €** |

## Sentinelle (SEN-n)

Aile volante de patrouille longue durée : détection précoce des fumées (caméra) et des points chauds (thermique) sur de grands secteurs.

| | |
|---|---|
| Type | voilure fixe |
| Chassis | Aile volante EPP 2,12 m (type Skywalker X8) |
| Masse vide kg | 2.29 |
| Propulsion | 1 moteur 3520 700 KV, hélice propulsive 12x8, ESC 60 A |
| Envergure m | 2.12 |
| Surface alaire m2 | 0.8 |
| Batterie | Li-ion 4S3P 21700 (Molicel P42A) — 154 Wh utilisables |
| Contrôleur de vol | Matek H743-WING (ArduPlane) |
| Calcul embarqué | Raspberry Pi Zero 2 W (détection fumée légère, 3 caméras visibles par adaptateur multi-caméras) |
| Radio | LoRa SX1276 868 MHz (télémétrie, alertes) |
| Puissance en croisière à Ifrane (25 °C) | 156 W |
| Vent maximal | 12 m/s |

**Capteurs**

- Raspberry Pi Camera Module 3 Wide (visible, 4608×2592 px, champ 102°×67°)
- Raspberry Pi Camera Module 3 Wide (visible, 4608×2592 px, champ 102°×67°, fixe, tournée de 90° vers la gauche)
- Raspberry Pi Camera Module 3 Wide (visible, 4608×2592 px, champ 102°×67°, fixe, tournée de 90° vers la droite)
- Melexis MLX90640 BAA (thermique, 32×24 px, champ 55°×35°)
- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Cellule aile volante EPP 2,1 m | 140 € |
| Moteur, hélice, ESC, 2 servos | 70 € |
| Matek H743-WING + GPS M10 | 110 € |
| Pack Li-ion 4S3P 21700 | 75 € |
| Raspberry Pi Zero 2 W + Camera Module 3 Wide | 60 € |
| 2 Camera Module 3 Wide latérales + adaptateur multi-caméras Arducam | 115 € |
| MLX90640 BAA (module I2C) | 65 € |
| Module LoRa SX1276 + antenne | 20 € |
| **Total** | **655 €** |

## Limites assumées du matériel low-cost

- **Capteur thermique MLX90640** : 32 × 24 pixels, sature à 300 °C ; il détecte bien un foyer (fort contraste) mais ne mesure pas sa température réelle.
- **Ultrason** (HC-SR04, MaxBotix) : portée < 5 m, réservé à l'atterrissage ; le **TF-Luna** (8 m) sert d'altimètre de précision.
- **Capteurs de flamme IR** type KY-026 : portée ~1 m, inutiles en vol ; non retenus.
- **Boules extinctrices** (1,3 kg) : efficaces sur un départ de feu de quelques minutes seulement ; un feu établi relève des moyens au sol.
- **Arduino** : pas de contrôleur de vol moderne ; un ESP32 sert de passerelle radio (Relais), le vol est confié à ArduPilot.
- **Altitude d'Ifrane** : air ~16 % moins dense qu'au niveau de la mer, d'où plus de puissance en stationnaire ; le froid réduit la capacité des batteries.
- **Réglementation** : importation et vol de drones soumis à autorisation au Maroc ; puissance radio 868 MHz à vérifier auprès de l'ANRT.
