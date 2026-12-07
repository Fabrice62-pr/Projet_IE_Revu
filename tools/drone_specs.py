"""Génère docs/DRONES.md : fiches des drones (data/drones/*.json) et performances CALCULÉES par le
modèle physique de la simulation (sim/drones/physics.py), à l'altitude de la base d'Ifrane.

    python tools/drone_specs.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sim.drones.physics import air_density, cold_factor  # noqa: E402
from sim.fleet import load_models  # noqa: E402

ALT = 1730.0           # base drones d'Ifrane (m)
CASES = [("été, 30 °C", 30.0), ("hiver, 0 °C", 0.0)]


def radius_km(m, rho, temp, loiter_s=300.0):
    """Rayon d'action sans vent : aller + temps sur zone + retour, 10 % de réserve, marge 15 %."""
    va = m.cruise_airspeed(rho)
    mass = m.mass_empty + m.payload_count * m.payload_unit_kg
    e = m.energy_wh * cold_factor(temp) * 0.9 / 1.15 * 3600
    p_loiter = m.power(mass, va if m.fixed_wing else 0.0, rho)
    e -= p_loiter * (loiter_s + 120)
    return max(0.0, e / m.power(mass, va, rho) * va / 2 / 1000)


def main() -> None:
    models = load_models()
    out = ["# Flotte de drones low-cost — fiches et performances calculées", "",
           "Généré par `python tools/drone_specs.py` à partir de `data/drones/*.json` et du modèle physique",
           f"de la simulation (`sim/drones/physics.py`), pour la base d'Ifrane ({ALT:.0f} m d'altitude).",
           "Prix indicatifs (composants grand public), à vérifier avant achat.", "",
           "## Synthèse", "",
           "| Modèle | Rôle | Masse au décollage | Énergie | Croisière | " + " | ".join(f"Autonomie {c}" for c, _ in CASES)
           + " | " + " | ".join(f"Rayon d'action {c}" for c, _ in CASES) + " | Coût |",
           "|---|---|---|---|---|" + "---|" * (2 * len(CASES)) + "---|"]
    for m in models.values():
        mass = m.mass_empty + m.payload_count * m.payload_unit_kg
        rho_e = air_density(ALT, CASES[0][1])
        cells = [f"{m.endurance_min(air_density(ALT, t), t):.0f} min" for _, t in CASES]
        rad = [f"{radius_km(m, air_density(ALT, t), t):.1f} km" for _, t in CASES]
        out.append(f"| **{m.name}** | {m.spec['description'].split(':')[0].split('.')[0]} | {mass:.2f} kg | "
                   f"{m.energy_wh:.0f} Wh | {m.cruise_airspeed(rho_e):.0f} m/s | " + " | ".join(cells) + " | "
                   + " | ".join(rad) + f" | {m.cost:.0f} € |")
    out += ["", "Rayon d'action : aller, 5 min sur zone, retour, 10 % de réserve et 15 % de marge, sans vent.",
            "Le vent le réduit fortement au retour face au vent : la simulation le calcule à chaque mission.", ""]
    for m in models.values():
        s = m.spec
        rho = air_density(ALT, 25.0)
        mass = m.mass_empty + m.payload_count * m.payload_unit_kg
        out += [f"## {m.name} ({m.prefix}-n)", "", s["description"], "",
                "| | |", "|---|---|",
                f"| Type | {'avion à décollage vertical (quadplane 4+1)' if m.vtol else 'voilure fixe' if m.fixed_wing else 'multirotor'} |"]
        for k, v in s["cellule"].items():
            out.append(f"| {k.replace('_', ' ').capitalize()} | {v} |")
        b = s["batterie"]
        out += [f"| Batterie | {b['type']} — {m.energy_wh:.0f} Wh utilisables |",
                f"| Contrôleur de vol | {s['electronique']['controleur_vol']} |",
                f"| Calcul embarqué | {s['electronique']['ordinateur']} |",
                f"| Radio | {s['electronique']['radio']} |",
                f"| Puissance en croisière à Ifrane (25 °C) | {m.power(mass, m.cruise_airspeed(rho), rho):.0f} W |"]
        if not m.fixed_wing:
            out.append(f"| Puissance en stationnaire à Ifrane (25 °C) | {m.power(mass, 0.0, rho):.0f} W |")
        p = s["performances"]
        out.append(f"| Vent maximal | {p['vent_max_ms']} m/s |")
        if m.payload:
            out.append(f"| Charge utile | {m.payload_count} × {m.payload['nom']} ({m.payload_unit_kg} kg) |")
        out += ["", "**Capteurs**", ""]
        for c in s.get("capteurs", []):
            extra = f", {c['resolution'][0]}×{c['resolution'][1]} px, champ {c['champ_deg'][0]}°×{c['champ_deg'][1]}°" if "champ_deg" in c else ""
            if c.get("orientation_deg"):
                o = float(c["orientation_deg"])
                extra += f", fixe, tournée de {abs(o):g}° vers la {'gauche' if o < 0 else 'droite'}"
            out.append(f"- {c['modele']} ({c['type']}{extra})")
        out += ["", "**Nomenclature**", "", "| Pièce | Prix |", "|---|---|"]
        for x in s.get("nomenclature", []):
            out.append(f"| {x['piece']} | {x['prix_eur']} € |")
        out += [f"| **Total** | **{m.cost:.0f} €** |", ""]
    out += ["## Limites assumées du matériel low-cost", "",
            "- **Capteur thermique MLX90640** : 32 × 24 pixels, sature à 300 °C ; il détecte bien un foyer (fort contraste) mais ne mesure pas sa température réelle.",
            "- **Ultrason** (HC-SR04, MaxBotix) : portée < 5 m, réservé à l'atterrissage ; le **TF-Luna** (8 m) sert d'altimètre de précision.",
            "- **Capteurs de flamme IR** type KY-026 : portée ~1 m, inutiles en vol ; non retenus.",
            "- **Boules extinctrices** (1,3 kg) : efficaces sur un départ de feu de quelques minutes seulement ; un feu établi relève des moyens au sol.",
            "- **Arduino** : pas de contrôleur de vol moderne ; un ESP32 sert de passerelle radio (Relais), le vol est confié à ArduPilot.",
            "- **Altitude d'Ifrane** : air ~16 % moins dense qu'au niveau de la mer, d'où plus de puissance en stationnaire ; le froid réduit la capacité des batteries.",
            "- **Réglementation** : importation et vol de drones soumis à autorisation au Maroc ; puissance radio 868 MHz à vérifier auprès de l'ANRT.", ""]
    (ROOT / "docs" / "DRONES.md").write_text("\n".join(out), encoding="utf-8")
    print("docs/DRONES.md écrit")


if __name__ == "__main__":
    main()
