"""Code embarqué (« IA embarquée ») des drones : à déployer sur le Raspberry Pi du drone.

Ce dossier ne dépend que de numpy (et de pymavlink pour la liaison avec l'autopilote, de la
bibliothèque Adafruit pour le capteur MLX90640 sur le vrai drone). La simulation (sim/) utilise le
MÊME module de détection (onboard/detection.py) : ce qui est validé en simulation est ce qui vole.

    python -m onboard --help
"""
