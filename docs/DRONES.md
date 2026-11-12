# Flotte de drones low-cost — fiches et performances calculées

Généré par `python tools/drone_specs.py` à partir de `data/drones/*.json` et du modèle physique
de la simulation (`sim/drones/physics.py`), pour la base d'Ifrane (1730 m d'altitude).
Prix indicatifs (composants grand public), à vérifier avant achat.

## Synthèse

| Modèle | Rôle | Masse au décollage | Énergie | Croisière | Autonomie été, 30 °C | Autonomie hiver, 0 °C | Rayon d'action été, 30 °C | Rayon d'action hiver, 0 °C | Coût |
|---|---|---|---|---|---|---|---|---|---|
| **Éclaireur** | Quadricoptère de confirmation  | 1.55 kg | 63 Wh | 10 m/s | 23 min | 21 min | 2.9 km | 2.3 km | 655 € |
| **Largueur** | Hexacoptère d'attaque des départs de feu  | 6.20 kg | 189 Wh | 8 m/s | 15 min | 14 min | 0.9 km | 0.6 km | 995 € |
| **Relais** | Quadricoptère relais radio LoRa  | 1.57 kg | 78 Wh | 11 m/s | 29 min | 25 min | 4.7 km | 3.8 km | 340 € |
| **Sentinelle** | Aile volante de patrouille longue durée  | 3.10 kg | 154 Wh | 18 m/s | 59 min | 53 min | 21.5 km | 17.9 km | 540 € |

Rayon d'action : aller, 5 min sur zone, retour, 10 % de réserve et 15 % de marge, sans vent.
Le vent le réduit fortement au retour face au vent : la simulation le calcule à chaque mission.

## Éclaireur (ECL-n)

Quadricoptère de confirmation : vole jusqu'à l'alerte, confirme le feu en thermique, le localise précisément et suit son évolution. IA embarquée (YOLO sur Hailo-8L).

| | |
|---|---|
| Type | multirotor |
| Chassis | F450 (450 mm) |
| Masse vide kg | 1.03 |
| Rotors | 4 |
| Helice pouces | 10 |
| Propulsion | 4 moteurs 2216 920 KV, ESC 4 x 30 A |
| Batterie | LiPo 4S 5000 mAh 50C — 63 Wh utilisables |
| Contrôleur de vol | Pixhawk 2.4.8 (ArduCopter) |
| Calcul embarqué | Raspberry Pi 5 4 Go + Hailo-8L (AI Kit, 13 TOPS) |
| Radio | LoRa SX1276 868 MHz + télémétrie SiK |
| Puissance en croisière à Ifrane (25 °C) | 161 W |
| Puissance en stationnaire à Ifrane (25 °C) | 195 W |
| Vent maximal | 10 m/s |

**Capteurs**

- Melexis MLX90640 BAA (thermique, 32×24 px, champ 55°×35°)
- Raspberry Pi Camera Module 3 (visible, 4608×2592 px, champ 66°×41°)
- Benewake TF-Luna (telemetre)
- Bosch BME680 (gaz)
- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Châssis F450, 4 moteurs 2216, ESC, hélices 10" | 95 € |
| Pixhawk 2.4.8 + GPS M10 + module d'alimentation | 130 € |
| LiPo 4S 5000 mAh (x2 pour l'échange) | 110 € |
| Raspberry Pi 5 4 Go + AI Kit Hailo-8L | 140 € |
| MLX90640 BAA + Camera Module 3 | 95 € |
| TF-Luna + BME680 | 40 € |
| LoRa SX1276 + radio SiK | 45 € |
| **Total** | **655 €** |

## Largueur (LAR-n)

Hexacoptère d'attaque des départs de feu : largue des boules extinctrices sur les points chauds désignés par la caméra thermique. Efficace uniquement sur un feu naissant.

| | |
|---|---|
| Type | multirotor |
| Chassis | Hexacoptère 680 mm (fibre de carbone) |
| Masse vide kg | 2.25 |
| Rotors | 6 |
| Helice pouces | 13 |
| Propulsion | 6 moteurs 4010 370 KV, ESC 6 x 40 A |
| Batterie | LiPo 6S 10000 mAh — 189 Wh utilisables |
| Contrôleur de vol | Pixhawk 2.4.8 (ArduCopter) |
| Calcul embarqué | Raspberry Pi 5 4 Go + Hailo-8L (visée des points chauds) |
| Radio | LoRa SX1276 868 MHz + télémétrie SiK |
| Puissance en croisière à Ifrane (25 °C) | 731 W |
| Puissance en stationnaire à Ifrane (25 °C) | 882 W |
| Vent maximal | 9 m/s |
| Charge utile | 2 × Boule extinctrice (poudre ABC, déclenchement au contact des flammes) (1.3 kg) |

**Capteurs**

- Melexis MLX90640 BAA (thermique, 32×24 px, champ 55°×35°)
- Benewake TF-Luna (telemetre)
- u-blox M10 (gps)

**Nomenclature**

| Pièce | Prix |
|---|---|
| Châssis hexa 680 mm, 6 moteurs 4010, ESC, hélices 13" | 330 € |
| Pixhawk 2.4.8 + GPS M10 | 120 € |
| LiPo 6S 10000 mAh | 170 € |
| Raspberry Pi 5 + AI Kit Hailo-8L | 140 € |
| MLX90640 + TF-Luna | 85 € |
| Pince de largage (2 servos), LoRa, radio SiK | 70 € |
| Boules extinctrices 1,3 kg (x2, consommables) | 80 € |
| **Total** | **995 €** |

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
| Masse vide kg | 2.25 |
| Propulsion | 1 moteur 3520 700 KV, hélice propulsive 12x8, ESC 60 A |
| Envergure m | 2.12 |
| Surface alaire m2 | 0.8 |
| Batterie | Li-ion 4S3P 21700 (Molicel P42A) — 154 Wh utilisables |
| Contrôleur de vol | Matek H743-WING (ArduPlane) |
| Calcul embarqué | Raspberry Pi Zero 2 W (détection fumée légère) |
| Radio | LoRa SX1276 868 MHz (télémétrie, alertes) |
| Puissance en croisière à Ifrane (25 °C) | 155 W |
| Vent maximal | 12 m/s |

**Capteurs**

- Raspberry Pi Camera Module 3 Wide (visible, 4608×2592 px, champ 102°×67°)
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
| MLX90640 BAA (module I2C) | 65 € |
| Module LoRa SX1276 + antenne | 20 € |
| **Total** | **540 €** |

## Limites assumées du matériel low-cost

- **Capteur thermique MLX90640** : 32 × 24 pixels, sature à 300 °C ; il détecte bien un foyer (fort contraste) mais ne mesure pas sa température réelle.
- **Ultrason** (HC-SR04, MaxBotix) : portée < 5 m, réservé à l'atterrissage ; le **TF-Luna** (8 m) sert d'altimètre de précision.
- **Capteurs de flamme IR** type KY-026 : portée ~1 m, inutiles en vol ; non retenus.
- **Boules extinctrices** (1,3 kg) : efficaces sur un départ de feu de quelques minutes seulement ; un feu établi relève des moyens au sol.
- **Arduino** : pas de contrôleur de vol moderne ; un ESP32 sert de passerelle radio (Relais), le vol est confié à ArduPilot.
- **Altitude d'Ifrane** : air ~16 % moins dense qu'au niveau de la mer, d'où plus de puissance en stationnaire ; le froid réduit la capacité des batteries.
- **Réglementation** : importation et vol de drones soumis à autorisation au Maroc ; puissance radio 868 MHz à vérifier auprès de l'ANRT.
