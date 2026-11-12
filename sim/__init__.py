"""Moteur de simulation géoréférencé (sans affichage) — remplace Godot comme source du monde.

Lancement :  python -m sim  [--zone ifrane] [--seed N] [--url ws://127.0.0.1:8765/sim]

Repère local (identique à celui de Godot, pour réutiliser le poste de commandement tel quel) :
x vers l'Est, z vers le Sud, en mètres, origine = centre de la ville de la zone ; y = altitude
au-dessus du niveau de la mer. La conversion vers latitude / longitude est publiée dans la carte
(message « map », champ meta.geo) : voir sim/geo.py.
"""
