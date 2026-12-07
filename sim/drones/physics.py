"""Physique des drones : atmosphère, puissance de vol, batterie.

Multirotor (théorie de Froude) :
    vitesse induite en stationnaire  v_h = sqrt(T / (2 ρ A))           A : surface des disques rotors
    en translation, v_i solution de  v_i = v_h² / sqrt(V² + v_i²)        (vol horizontal)
    P = (T · v_i + ½ ρ V³ CdA) / η                                        η : rendement global
Voilure fixe (polaire parabolique) :
    D = ½ ρ V² S (Cd0 + CL² / (π e A)),  CL = m g / (½ ρ V² S),  P = D · V / η
Atmosphère standard (pression) avec la température réelle de la météo.
Batterie : énergie utilisable réduite par le froid (LiPo / Li-ion, ~-15 % à 0 °C).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

G = 9.81


def air_density(alt_m: float, temp_c: float) -> float:
    p = 101325.0 * (1.0 - 2.25577e-5 * alt_m) ** 5.25588
    return p / (287.05 * (temp_c + 273.15))


def cold_factor(temp_c: float) -> float:
    """Part de la capacité nominale disponible selon la température de la batterie."""
    if temp_c >= 20:
        return 1.0
    if temp_c >= 0:
        return 0.85 + 0.15 * temp_c / 20.0
    return max(0.55, 0.85 + 0.015 * temp_c)


@dataclass
class Model:
    """Fiche technique d'un modèle de drone (data/drones/<id>.json) et grandeurs dérivées."""
    spec: dict

    def __post_init__(self) -> None:
        s = self.spec
        self.id = s["id"]
        self.name = s["nom"]
        self.role = s["role"]
        self.prefix = s["prefixe"]
        # « vtol » : avion à décollage vertical (quadplane ArduPilot 4+1) ; vole en avion (voilure fixe), et ne passe en
        # vol stationnaire (rotors de sustentation) que pour décoller, atterrir et larguer
        self.vtol = s["type"] == "vtol"
        self.fixed_wing = s["type"] in ("voilure_fixe", "vtol")
        c, b, p = s["cellule"], s["batterie"], s["performances"]
        self.payload = s.get("charge_utile") or None
        self.payload_count = int(self.payload["nombre"]) if self.payload else 0
        self.payload_unit_kg = float(self.payload["masse_unitaire_kg"]) if self.payload else 0.0
        self.mass_empty = float(c["masse_vide_kg"]) + float(b["masse_kg"])         # sans charge utile
        self.energy_wh = float(b["tension_v"]) * float(b["capacite_ah"]) * float(b.get("utilisable", 0.85))
        self.avionics_w = float(s["electronique"].get("puissance_w", 8))
        self.landed_w = float(s["electronique"].get("puissance_pose_w", self.avionics_w))
        aero = s.get("aero", {})
        self.eta = float(aero.get("rendement", 0.5))
        self.cda = float(aero.get("cda_m2", 0.05))
        self.cd0 = float(aero.get("cd0", 0.03))
        self.oswald = float(aero.get("oswald", 0.8))
        if self.fixed_wing:
            self.wing_area = float(c["surface_alaire_m2"])
            self.aspect = float(c["envergure_m"]) ** 2 / self.wing_area
        if not self.fixed_wing or self.vtol:
            r = float(c["helice_pouces"]) * 0.0254 / 2
            self.disk_area = int(c["rotors"]) * math.pi * r * r
        self.eta_hover = float(aero.get("rendement_stationnaire", self.eta))
        self.v_cruise = float(p["vitesse_croisiere_ms"])
        self.v_max = float(p["vitesse_max_ms"])
        self.v_min = float(p.get("vitesse_min_ms", 0.0))
        self.v_hover = float(p.get("vitesse_stationnaire_max_ms", self.v_cruise))     # VTOL : vitesse en mode multirotor
        self.transition_m = float(p.get("distance_transition_m", 150.0))             # VTOL : passage avion <-> stationnaire
        self.va_hover_max = float(p.get("vitesse_air_stationnaire_max_ms", self.v_max))  # VTOL : tenue face au vent
        # perte de liaison : retour automatique (défaut) ou mission poursuivie en autonomie (FS_LONG_ACTN = 0)
        self.link_loss_continue = s["electronique"].get("perte_liaison") == "continuer_mission"
        self.accel = float(p.get("acceleration_ms2", 2.0))
        self.climb = float(p["montee_ms"])
        self.descent = float(p["descente_ms"])
        self.wind_max = float(p["vent_max_ms"])
        self.bank_max = math.radians(float(p.get("inclinaison_max_deg", 35)))
        self.ceiling_agl = float(p.get("plafond_agl_m", 120))
        m = s.get("mission", {})
        self.mission_agl = float(m.get("altitude_agl_m", 80))
        self.orbit_r = float(m.get("orbite_rayon_m", 60))
        self.drop_h = float(m.get("hauteur_largage_m", 15))
        self.drop_precision = float(m.get("precision_largage_m", 4))
        self.sensors = {c["id"]: c for c in s.get("capteurs", [])}
        self.radio_gain = float((s.get("radio") or {}).get("gain_antenne_dbi", 2.0))
        self.cost = sum(float(x.get("prix_eur", 0)) for x in s.get("nomenclature", []))

    # ------------------------------------------------------------- puissance
    def power(self, mass: float, airspeed: float, rho: float, climb: float = 0.0, hover: bool = False) -> float:
        """Puissance électrique totale (W) en vol, avionique comprise. hover : VTOL en vol stationnaire (rotors de
        sustentation), sinon en avion."""
        w = mass * G
        if self.fixed_wing and not (hover and self.vtol):
            v = max(airspeed, self.v_min)
            q = 0.5 * rho * v * v
            cl = w / (q * self.wing_area)
            drag = q * self.wing_area * (self.cd0 + cl * cl / (math.pi * self.oswald * self.aspect))
            p = (drag * v + w * max(climb, 0.0)) / self.eta
        else:
            vh = math.sqrt(w / (2 * rho * self.disk_area))
            vi = vh
            for _ in range(8):                              # point fixe, converge vite
                vi = vh * vh / math.sqrt(airspeed * airspeed + vi * vi)
            p = (w * (vi + max(climb, 0.0)) + 0.5 * rho * airspeed ** 3 * self.cda) / (self.eta_hover if self.vtol else self.eta)
        return p + self.avionics_w

    def land_hover_wh(self, mass: float, rho: float) -> float:
        """VTOL : énergie (Wh) de la transition et de la descente verticale à l'arrivée (0 pour les autres)."""
        if not self.vtol:
            return 0.0
        return self.power(mass, 0.0, rho, hover=True) * (10.0 + self.mission_agl / max(self.descent, 0.5)) / 3600.0

    def cruise_airspeed(self, rho: float) -> float:
        """Vitesse air de croisière. Voilure fixe : même vitesse INDIQUÉE qu'au niveau de la mer
        (même marge au décrochage), donc vitesse vraie plus grande en altitude."""
        return self.v_cruise * math.sqrt(1.225 / rho) if self.fixed_wing else self.v_cruise

    def endurance_min(self, rho: float, temp_c: float, payload: int | None = None) -> float:
        """Autonomie théorique (min) en croisière, charge utile pleine par défaut."""
        n = self.payload_count if payload is None else payload
        mass = self.mass_empty + n * self.payload_unit_kg
        return self.energy_wh * cold_factor(temp_c) / self.power(mass, self.cruise_airspeed(rho), rho) * 60.0

    def turn_radius(self, v: float) -> float:
        return v * v / (G * math.tan(self.bank_max)) if self.fixed_wing else 0.0
